from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timezone, timedelta

from fastapi import FastAPI, Depends, HTTPException, status, Response, Request, UploadFile, File
from fastapi.responses import FileResponse
from app import avatars
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from urllib.parse import urlparse, quote
import logging
import re
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.database import get_db, init_db
from app.models import User, ProductAccess, PasswordResetToken, EmailVerificationToken
from app.products import (
    ensure_default_products,
    grant_product_access,
    catalog_public,
    is_known_product,
    default_slugs,
    get_product,
)
from app.schemas import (
    SignupRequest,
    LoginRequest,
    TokenResponse,
    UserOut,
    UserUpdate,
    PasswordChange,
    PasswordResetRequest,
    PasswordResetConfirm,
    GrantProductAccess,
    EmailVerifyRequest,
)
from app.email_util import generate_code, send_welcome_and_verify, send_password_reset_code, send_password_changed
from app.security import (
    hash_password,
    verify_password,
    create_access_token,
    create_refresh_token,
    revoke_refresh_token,
    revoke_all_refresh_tokens,
    get_current_user,
    get_optional_user,
    get_user_from_refresh,
    hash_token,
)
import secrets

settings = get_settings()
logger = logging.getLogger("collab.accounts")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if not settings.cookie_domain:
        logger.warning(
            "COOKIE_DOMAIN is empty: session cookies are host-only and suite apps on other "
            "subdomains will NOT see the Accounts login. Set COOKIE_DOMAIN=.collab.name.ng in production."
        )
    yield


app = FastAPI(
    title="Collab Accounts",
    description="Central identity service for Collab Workspace (Editor, Project, Decks, Venue, …)",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    swagger_ui_parameters={
        "persistAuthorization": True,
        "displayRequestDuration": True,
        "filter": True,
        "tryItOutEnabled": True,
        "syntaxHighlight.theme": "obsidian",
        "customCssUrl": "/static/swagger-theme.css",
    },
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    # Also allow any https://*.COOKIE_DOMAIN suite app (or CORS_ORIGIN_REGEX) so new apps
    # can call /auth/* with credentials without editing CORS_ORIGINS every time.
    allow_origin_regex=settings.effective_cors_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _cookie_samesite() -> str:
    v = (settings.cookie_samesite or "lax").strip().lower()
    return v if v in ("lax", "strict", "none") else "lax"


def _cookie_secure() -> bool:
    # Browsers reject SameSite=None cookies that are not Secure.
    return True if _cookie_samesite() == "none" else settings.cookie_secure


def _set_auth_cookies(response: Response, access_token: str, refresh_token: str) -> None:
    common = {
        "httponly": True,
        "secure": _cookie_secure(),
        "samesite": _cookie_samesite(),
        "domain": settings.cookie_domain or None,
        "path": "/",
    }
    response.set_cookie(
        key="access_token",
        value=access_token,
        max_age=settings.access_token_expire_minutes * 60,
        **common,
    )
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        max_age=settings.refresh_token_expire_days * 24 * 3600,
        **common,
    )


def _clear_auth_cookies(response: Response) -> None:
    for key in ("access_token", "refresh_token"):
        response.delete_cookie(
            key=key,
            domain=settings.cookie_domain or None,
            path="/",
            secure=_cookie_secure(),
            httponly=True,
            samesite=_cookie_samesite(),
        )


# ---------- Suite app return-URL handling ----------

_NEXT_PARAMS = ("next", "redirect_uri", "redirect_url", "redirect", "return_to", "returnTo", "return_url", "continue", "callback")


def _allowed_redirect_hosts() -> set[str]:
    hosts: set[str] = set(settings.allowed_redirect_hosts_list)
    for origin in settings.cors_origins_list:
        h = urlparse(origin).hostname
        if h:
            hosts.add(h.lower())
    from app.products import PRODUCTS
    for p in PRODUCTS:
        h = urlparse(p.url).hostname if p.url else None
        if h:
            hosts.add(h.lower())
    app_host = urlparse(settings.app_url).hostname
    if app_host:
        hosts.add(app_host.lower())
    return hosts


def _safe_next(url: str | None) -> str | None:
    """Return url if it is safe to redirect to (relative path or a known suite host), else None."""
    if not url:
        return None
    url = url.strip()
    if not url or "\\" in url or any(c in url for c in "\r\n\t"):
        return None
    if url.startswith("/") and not url.startswith("//"):
        return url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if host in _allowed_redirect_hosts():
        return url
    parent = settings.cookie_parent_domain
    if parent and (host == parent or host.endswith("." + parent)):
        return url
    return None


def _next_from_request(request: Request) -> str | None:
    for key in _NEXT_PARAMS:
        v = request.query_params.get(key)
        if v:
            return _safe_next(v)
    return None


def _session_user(request: Request, response: Response, db: Session) -> User | None:
    """
    Resolve the browser session: valid access token first, otherwise silently
    rotate the refresh-token cookie and set fresh cookies on `response`.
    This is what lets a user who logged in on Accounts be recognised by suite
    apps even after the short-lived access token has expired.
    """
    from app.security import decode_access_token
    token = None
    auth = request.headers.get("Authorization")
    if auth and auth.startswith("Bearer "):
        token = auth[7:]
    if not token:
        token = request.cookies.get("access_token")
    if token:
        uid = decode_access_token(token)
        if uid:
            user = db.query(User).filter(User.id == uid, User.is_active == True).first()  # noqa: E712
            if user:
                return user
    raw = request.cookies.get("refresh_token")
    if raw:
        user = get_user_from_refresh(db, raw)
        if user:
            revoke_refresh_token(db, raw)
            access, _ = create_access_token(user.id)
            ua = request.headers.get("user-agent")
            ip = request.client.host if request.client else None
            new_refresh = create_refresh_token(db, user.id, user_agent=ua, ip=ip)
            _set_auth_cookies(response, access, new_refresh)
            request.state.new_access_token = access
            return user
    return None


def _redirect_with_cookies(url: str, source: Response) -> RedirectResponse:
    r = RedirectResponse(url, status_code=302)
    for k, v in source.headers.items():
        if k.lower() == "set-cookie":
            r.headers.append("set-cookie", v)
    return r


def _user_out(user: User, db: Session) -> UserOut:
    # Backfill any new *default* suite products the user is missing
    products = ensure_default_products(db, user)
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        username=user.username,
        date_of_birth=user.date_of_birth,
        phone=user.phone,
        country=user.country,
        school=user.school,
        bio=user.bio or "",
        avatar_color=user.avatar_color,
        avatar_url=user.avatar_url,
        role=user.role,
        email_verified=user.email_verified,
        is_active=user.is_active,
        created_at=user.created_at,
        products=products,
    )


def _issue_tokens(response: Response, user: User, db: Session, request: Request) -> TokenResponse:
    access, expires_in = create_access_token(user.id)
    ua = request.headers.get("user-agent")
    ip = request.client.host if request.client else None
    refresh = create_refresh_token(db, user.id, user_agent=ua, ip=ip)
    _set_auth_cookies(response, access, refresh)
    return TokenResponse(
        access_token=access,
        expires_in=expires_in,
        user=_user_out(user, db),
    )


def _create_email_verification(db: Session, user: User) -> str:
    """Create a short Nigerian-word verification code and persist its hash."""
    db.query(EmailVerificationToken).filter(
        EmailVerificationToken.user_id == user.id,
        EmailVerificationToken.used == False,  # noqa: E712
    ).update({"used": True})
    code = generate_code()
    row = EmailVerificationToken(
        user_id=user.id,
        token_hash=hash_token(code.lower()),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
    )
    db.add(row)
    db.commit()
    return code


def _create_password_reset(db: Session, user: User) -> str:
    """Create a short Nigerian-word reset code and persist its hash."""
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id,
        PasswordResetToken.used == False,  # noqa: E712
    ).update({"used": True})
    code = generate_code()
    row = PasswordResetToken(
        user_id=user.id,
        token_hash=hash_token(code.lower()),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(row)
    db.commit()
    return code



# ---------- Root + Health ----------


from fastapi.responses import PlainTextResponse


@app.get("/static/swagger-theme.css", include_in_schema=False)
def swagger_theme_css():
    """Collab indigo/green theme for Swagger UI (/docs), with night mode support."""
    return PlainTextResponse(
        content="""
:root {
  --collab-primary: #5C5DE2;
  --collab-deep: #4F55D8;
  --collab-green: #20A653;
  --collab-bg: #F4F5F7;
  --collab-surface: #FEFEFE;
  --collab-text: #202022;
  --collab-muted: #747277;
  --collab-border: #E5E6E9;
}
@media (prefers-color-scheme: dark) {
  :root {
    --collab-bg: #111217;
    --collab-surface: #1D2027;
    --collab-text: #F2F2F4;
    --collab-muted: #A7A8B0;
    --collab-border: #30333D;
  }
}
html body {
  background:
    radial-gradient(circle at 12% 10%, rgba(92,93,226,0.10) 0%, transparent 50%),
    radial-gradient(circle at 88% 80%, rgba(32,166,83,0.07) 0%, transparent 55%),
    var(--collab-bg) !important;
  color: var(--collab-text);
  font-family: Inter, system-ui, -apple-system, Segoe UI, Roboto, sans-serif !important;
}
.swagger-ui .topbar { background: var(--collab-surface) !important; border-bottom: 1px solid var(--collab-border); box-shadow: none; }
.swagger-ui .info .title { color: var(--collab-text) !important; font-weight: 650; }
.swagger-ui .info .title small.version-stamp { background: rgba(92,93,226,0.12); color: var(--collab-primary); }
.swagger-ui .scheme-container { background: var(--collab-surface) !important; box-shadow: none; border: 1px solid var(--collab-border); border-radius: 10px; }
.swagger-ui .opblock.opblock-post { border-color: rgba(92,93,226,0.35); background: rgba(92,93,226,0.04); }
.swagger-ui .opblock.opblock-post .opblock-summary-method { background: var(--collab-primary); }
.swagger-ui .opblock.opblock-get { border-color: rgba(32,166,83,0.35); background: rgba(32,166,83,0.04); }
.swagger-ui .opblock.opblock-get .opblock-summary-method { background: var(--collab-green); }
.swagger-ui .opblock.opblock-put { border-color: rgba(68,122,166,0.4); background: rgba(68,122,166,0.05); }
.swagger-ui .opblock.opblock-put .opblock-summary-method { background: #447AA6; }
.swagger-ui .opblock.opblock-delete .opblock-summary-method { background: #DC2626; }
.swagger-ui .btn.authorize { background: var(--collab-primary); border-color: var(--collab-primary); color: #fff; }
.swagger-ui .btn.authorize svg { fill: #fff; }
.swagger-ui .btn.execute { background: var(--collab-primary) !important; border-color: var(--collab-primary) !important; }
.swagger-ui .opblock-tag { color: var(--collab-text) !important; border-bottom: 1px solid var(--collab-border); }
.swagger-ui section.models { background: var(--collab-surface); border: 1px solid var(--collab-border); border-radius: 10px; }
.swagger-ui input[type=text], .swagger-ui textarea, .swagger-ui select {
  border-color: var(--collab-border) !important;
  background: var(--collab-surface) !important;
  color: var(--collab-text) !important;
}
.swagger-ui .dialog-ux .modal-ux { background: var(--collab-surface); border-color: var(--collab-border); }
""",
        media_type="text/css",
    )


_APP_DIR = Path(__file__).resolve().parent


def _load_html(name: str) -> str:
    return (_APP_DIR / name).read_text(encoding="utf-8")


def _landing_or_redirect(request: Request, db: Session):
    """
    Serve the landing page. If a suite app sent the user here with a return URL
    (?next= / ?redirect_uri= / ?return_to= …) and the user already has a session,
    bounce straight back to the app with fresh shared cookies.
    """
    nxt = _next_from_request(request)
    if nxt:
        tmp = Response()
        user = _session_user(request, tmp, db)
        if user:
            return _redirect_with_cookies(nxt, tmp)
    return HTMLResponse(_load_html("templates_landing.html"))


@app.get("/", response_class=HTMLResponse)
def root(request: Request, db: Session = Depends(get_db)):
    """Sleek public landing: login / signup / dashboard. Does not mention /hq."""
    return _landing_or_redirect(request, db)


# Friendly entry points suite apps can link to, e.g.
#   https://accounts.collab.name.ng/login?next=https://teams.collab.name.ng/dashboard
@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
@app.get("/signin", response_class=HTMLResponse, include_in_schema=False)
@app.get("/signup", response_class=HTMLResponse, include_in_schema=False)
@app.get("/register", response_class=HTMLResponse, include_in_schema=False)
@app.get("/forgot", response_class=HTMLResponse, include_in_schema=False)
@app.get("/forgot-password", response_class=HTMLResponse, include_in_schema=False)
@app.get("/reset-password", response_class=HTMLResponse, include_in_schema=False)
def landing_aliases(request: Request, db: Session = Depends(get_db)):
    return _landing_or_redirect(request, db)


@app.get("/auth/continue", include_in_schema=False)
@app.get("/auth/authorize", include_in_schema=False)
def auth_continue(request: Request, db: Session = Depends(get_db)):
    """
    Send a signed-in user back to the suite app that asked for login.
    Not signed in → landing login form, keeping the return URL.
    """
    nxt = _next_from_request(request)
    tmp = Response()
    user = _session_user(request, tmp, db)
    if not user:
        q = f"?next={quote(nxt, safe='')}" if nxt else ""
        return RedirectResponse(f"/login{q}", status_code=302)
    return _redirect_with_cookies(nxt or "/", tmp)


@app.get("/logout", include_in_schema=False)
def logout_redirect(request: Request, db: Session = Depends(get_db)):
    """Browser logout for suite apps: clears shared cookies, then returns to ?next= (or /)."""
    nxt = _next_from_request(request) or "/"
    r = RedirectResponse(nxt, status_code=302)
    raw = request.cookies.get("refresh_token")
    if raw:
        revoke_refresh_token(db, raw)
    _clear_auth_cookies(r)
    return r


@app.get("/hq", response_class=HTMLResponse, include_in_schema=False)
def hq():
    """Technical status page (previous landing). Not linked from the public landing."""
    return _load_html("templates_hq.html")


@app.get("/health")
def health():
    return {"status": "ok", "service": "accounts"}


# ---------- Auth ----------

@app.post("/auth/signup", response_model=TokenResponse, status_code=201)
def signup(body: SignupRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    email = body.email.lower().strip()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email already registered")

    if body.username:
        if db.query(User).filter(User.username == body.username).first():
            raise HTTPException(status_code=400, detail="Username already taken")

    if body.phone:
        if db.query(User).filter(User.phone == body.phone).first():
            raise HTTPException(status_code=400, detail="Phone number already registered")

    user = User(
        email=email,
        password_hash=hash_password(body.password),
        display_name=body.display_name.strip(),
        username=body.username,
        date_of_birth=body.date_of_birth,
        phone=body.phone,
        country=(body.country or None),
        school=(body.school or None),
        email_verified=False,
    )
    db.add(user)
    try:
        db.commit()
        db.refresh(user)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Email, username, or phone already exists")

    ensure_default_products(db, user)

    # Welcome + email verification code (never the password)
    code = _create_email_verification(db, user)
    send_welcome_and_verify(user.email, user.display_name, code)

    return _issue_tokens(response, user, db, request)


@app.post("/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    identifier = body.login.strip()
    user = None
    if "@" in identifier:
        user = db.query(User).filter(User.email == identifier.lower()).first()
    if not user:
        user = db.query(User).filter(User.username == identifier.lower()).first()
    if not user:
        user = db.query(User).filter(User.email == identifier.lower()).first()

    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email/username or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")

    return _issue_tokens(response, user, db, request)


@app.post("/auth/refresh", response_model=TokenResponse)
async def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    raw = request.cookies.get("refresh_token")
    if not raw:
        # also accept JSON body {"refresh_token": "..."} or X-Refresh-Token header (server-side apps)
        raw = request.headers.get("X-Refresh-Token")
    if not raw:
        try:
            data = await request.json()
            if isinstance(data, dict):
                raw = data.get("refresh_token")
        except Exception:
            raw = None

    if not raw:
        # fallback: try Authorization is not used for refresh; cookie preferred
        raise HTTPException(status_code=401, detail="No refresh token")

    user = get_user_from_refresh(db, raw)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    # rotate refresh token
    revoke_refresh_token(db, raw)
    return _issue_tokens(response, user, db, request)


@app.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    raw = request.cookies.get("refresh_token")
    if raw:
        revoke_refresh_token(db, raw)
    _clear_auth_cookies(response)
    return {"ok": True}


@app.get("/auth/me", response_model=UserOut)
def me(request: Request, response: Response, db: Session = Depends(get_db)):
    """
    Current user. Accepts `Authorization: Bearer <access_token>` (server-to-server,
    e.g. Teams) or the shared `access_token` cookie. If the access token has expired
    but the browser still has a valid refresh cookie, the session is renewed silently.
    """
    user = _session_user(request, response, db)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return _user_out(user, db)


@app.get("/auth/session")
def session_status(request: Request, response: Response, db: Session = Depends(get_db)):
    """
    Non-throwing session check for suite apps (browser fetch with credentials: 'include').
    Returns {authenticated: false} instead of 401 so apps can decide to redirect to /login.
    """
    user = _session_user(request, response, db)
    if not user:
        return {"authenticated": False, "user": None}
    return {"authenticated": True, "user": _user_out(user, db)}


# ---------- Profile ----------

@app.patch("/auth/me", response_model=UserOut)
def update_me(
    body: UserUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Any tool (Teams, Editor, Project, …) can PATCH here.
    Only the fields that are sent are updated. This is the single write path
    for profile data — no per-tool profile tables for core fields.
    """
    if body.display_name is not None:
        user.display_name = body.display_name.strip()
    if body.username is not None:
        existing = db.query(User).filter(User.username == body.username, User.id != user.id).first()
        if existing:
            raise HTTPException(status_code=400, detail="Username already taken")
        user.username = body.username
    if body.date_of_birth is not None:
        user.date_of_birth = body.date_of_birth or None
    if body.phone is not None:
        user.phone = body.phone or None
    if body.country is not None:
        user.country = body.country or None
    if body.school is not None:
        user.school = body.school or None
    if body.avatar_color is not None:
        user.avatar_color = body.avatar_color
    if body.avatar_url is not None:
        if body.avatar_url and not re.match(r"^(https?://|/)", body.avatar_url):
            raise HTTPException(status_code=400, detail="avatar_url must be an http(s) URL")
        user.avatar_url = body.avatar_url or None
    if body.bio is not None:
        user.bio = body.bio

    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    return _user_out(user, db)


# ---------- Profile picture ----------

def _require_session(request: Request, response: Response, db: Session) -> User:
    user = _session_user(request, response, db)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


@app.post("/auth/me/avatar", response_model=UserOut)
async def upload_avatar(request: Request, response: Response, file: UploadFile = File(...),
                        db: Session = Depends(get_db)):
    """
    Upload a profile picture (multipart field `file`). The image is centre-cropped,
    resized to 256x256 and stored as WebP. Returns the updated user; `avatar_url`
    is an absolute URL every suite app (Teams, Editor, …) can display.
    """
    user = _require_session(request, response, db)
    limit = settings.avatar_max_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"Image is larger than {settings.avatar_max_mb} MB")
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    try:
        webp = avatars.process(data)
    except avatars.AvatarError as e:
        raise HTTPException(status_code=400, detail=str(e))
    old = user.avatar_url
    try:
        user.avatar_url = avatars.save(user.id, webp, str(request.base_url))
    except Exception:
        logger.exception("avatar storage failed")
        raise HTTPException(status_code=503, detail="Could not store the image right now")
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    if old and old != user.avatar_url:
        avatars.delete(old, user.id)
    return _user_out(user, db)


@app.delete("/auth/me/avatar", response_model=UserOut)
def delete_avatar(request: Request, response: Response, db: Session = Depends(get_db)):
    """Remove the profile picture; apps fall back to initials on avatar_color."""
    user = _require_session(request, response, db)
    old = user.avatar_url
    user.avatar_url = None
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    avatars.delete(old, user.id)
    return _user_out(user, db)


@app.get("/avatars/{name}", include_in_schema=False)
def serve_avatar(name: str):
    if not avatars.NAME_RE.match(name):
        raise HTTPException(status_code=404)
    path = avatars.local_dir() / name
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/webp", headers={
        "Cache-Control": "public, max-age=31536000, immutable",
        "Access-Control-Allow-Origin": "*",
        "Cross-Origin-Resource-Policy": "cross-origin",
    })


@app.post("/auth/change-password")
def change_password(
    body: PasswordChange,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    user.updated_at = datetime.now(timezone.utc)
    db.add(user)
    db.commit()
    db.refresh(user)
    if not verify_password(body.new_password, user.password_hash):
        raise HTTPException(status_code=500, detail="Password update failed verification — please try again")
    revoke_all_refresh_tokens(db, user.id)
    send_password_changed(user.email, user.display_name)
    return {"ok": True}


# ---------- Password reset (token only – wire email later) ----------

@app.post("/auth/password-reset/request")
def password_reset_request(body: PasswordResetRequest, db: Session = Depends(get_db)):
    """Always returns ok (do not leak whether email exists). Sends a short code only — never the password."""
    email = body.email.lower().strip()
    user = db.query(User).filter(User.email == email).first()
    if user:
        code = _create_password_reset(db, user)
        send_password_reset_code(user.email, user.display_name, code)
    return {"ok": True}


@app.post("/auth/password-reset/confirm")
def password_reset_confirm(body: PasswordResetConfirm, db: Session = Depends(get_db)):
    th = hash_token(body.code.strip().lower())
    row = (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.token_hash == th,
            PasswordResetToken.used == False,  # noqa: E712
        )
        .first()
    )
    expires = row.expires_at if row else None
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if not row or expires is None or expires < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Invalid or expired code")

    user = db.query(User).filter(User.id == row.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail="Invalid code")

    new_hash = hash_password(body.new_password)
    # Persist password change FIRST in its own clear transaction path
    user.password_hash = new_hash
    user.updated_at = datetime.now(timezone.utc)
    row.used = True
    db.add(user)
    db.add(row)
    db.commit()

    # Sanity: re-load and confirm the new hash is what we stored
    db.refresh(user)
    if not verify_password(body.new_password, user.password_hash):
        raise HTTPException(
            status_code=500,
            detail="Password update failed verification — please try again",
        )

    # Invalidate sessions after password is safely stored
    revoke_all_refresh_tokens(db, user.id)
    return {"ok": True}


# ---------- Email verification ----------


@app.post("/auth/verify-email")
def verify_email(
    body: EmailVerifyRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.email_verified:
        return {"ok": True, "already_verified": True}

    code = body.code.strip().lower()
    th = hash_token(code)
    row = (
        db.query(EmailVerificationToken)
        .filter(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.token_hash == th,
            EmailVerificationToken.used == False,  # noqa: E712
        )
        .first()
    )
    if not row or row.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")

    user.email_verified = True
    row.used = True
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}


@app.post("/auth/verify-email/resend")
def resend_verification(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.email_verified:
        return {"ok": True, "already_verified": True}
    code = _create_email_verification(db, user)
    send_welcome_and_verify(user.email, user.display_name, code)
    return {"ok": True}


# ---------- Product catalog
# ---------- Product catalog + access ----------

@app.get("/auth/products/catalog")
def products_catalog():
    """
    Public suite catalog.
    `default: true`  → auto-granted to every account.
    `default: false` → invite / admin only (not given to all users).
    """
    return {"products": catalog_public()}


@app.get("/auth/products")
def my_products(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # Ensure new default suite apps appear without requiring re-signup
    ensure_default_products(db, user)
    return [{"product": p.product, "role": p.role} for p in user.product_access]


@app.post("/auth/products", status_code=201)
def grant_product(
    body: GrantProductAccess,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Grant (or update) product access for the current user.
    Optional / non-default platforms are granted this way (or by an admin later).
    Unknown product slugs are allowed so you can roll out tools before listing them
    as default, but prefer registering them in app/products.py.
    """
    product = (body.product or "").strip().lower()
    if not product:
        raise HTTPException(status_code=400, detail="product is required")
    grant_product_access(db, user, product, role=body.role or "member")
    return {"ok": True, "product": product, "role": body.role or "member"}


@app.delete("/auth/products/{product}", status_code=200)
def revoke_product(
    product: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Remove access to a product.
    Default suite products will be re-granted on the next session unless you
    mark them default=False in the catalog.
    """
    product = product.strip().lower()
    row = (
        db.query(ProductAccess)
        .filter(ProductAccess.user_id == user.id, ProductAccess.product == product)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Product access not found")
    db.delete(row)
    db.commit()
    return {"ok": True, "product": product}


# ---------- Internal helper for other services ----------

@app.get("/internal/users/{user_id}", response_model=UserOut)
def internal_get_user(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Simple internal endpoint. Protect later with a shared secret header.
    Other services can call this to resolve a user by id.
    """
    # Optional: require X-Internal-Key header
    # key = request.headers.get("X-Internal-Key")
    # if key != settings.internal_key: raise HTTPException(403)

    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()  # noqa: E712
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return _user_out(user, db)


@app.get("/internal/users/by-email/{email}", response_model=UserOut)
def internal_get_user_by_email(email: str, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == email.lower(), User.is_active == True).first()  # noqa: E712
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return _user_out(user, db)
