from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Depends, HTTPException, status, Response, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.database import get_db, init_db
from app.models import User, ProductAccess, PasswordResetToken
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
)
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Collab Accounts",
    description="Central identity service for Collab Workspace (Editor, Project, Teams, Meet, …)",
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
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _set_auth_cookies(response: Response, access_token: str, refresh_token: str) -> None:
    common = {
        "httponly": True,
        "secure": settings.cookie_secure,
        "samesite": settings.cookie_samesite,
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
        )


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


@app.get("/", response_class=HTMLResponse)
def root():
    return """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Collab Accounts</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;650;700&display=swap" rel="stylesheet">
  <style>
    :root {
      --primary: #5C5DE2;
      --primary-deep: #4F55D8;
      --primary-tint: #E6E6F5;
      --soft-green: #E3EEE9;
      --accent-green: #20A653;
      --blue-gray: #447AA6;
      --bg: #F4F5F7;
      --surface: #FEFEFE;
      --text: #202022;
      --text-secondary: #747277;
      --border: #E5E6E9;
      --shadow: 0 4px 24px rgba(92, 93, 226, 0.06);
    }
    html.dark {
      --bg: #111217;
      --surface: #1D2027;
      --text: #F2F2F4;
      --text-secondary: #A7A8B0;
      --border: #30333D;
      --primary-tint: rgba(92, 93, 226, 0.14);
      --shadow: 0 4px 24px rgba(0, 0, 0, 0.35);
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: Inter, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      background:
        radial-gradient(circle at 15% 12%, rgba(92, 93, 226, 0.09) 0%, rgba(230, 230, 245, 0.05) 28%, transparent 58%),
        radial-gradient(circle at 82% 74%, rgba(32, 166, 83, 0.07) 0%, rgba(227, 238, 233, 0.06) 26%, transparent 60%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
      transition: background 0.22s ease, color 0.22s ease;
    }
    html.dark body {
      background:
        radial-gradient(circle at 15% 12%, rgba(92, 93, 226, 0.16) 0%, rgba(79, 85, 216, 0.07) 28%, transparent 58%),
        radial-gradient(circle at 82% 74%, rgba(32, 166, 83, 0.10) 0%, rgba(32, 166, 83, 0.04) 28%, transparent 62%),
        var(--bg);
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 40px 36px;
      max-width: 440px;
      width: 100%;
      box-shadow: var(--shadow);
      text-align: center;
      position: relative;
    }
    .theme-btn {
      position: absolute;
      top: 14px;
      right: 14px;
      width: 34px;
      height: 34px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text-secondary);
      cursor: pointer;
      font-size: 0.95rem;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .theme-btn:hover { background: var(--primary-tint); color: var(--primary); }
    .logo {
      width: 48px;
      height: 48px;
      border-radius: 12px;
      background: linear-gradient(135deg, var(--primary) 0%, var(--primary-deep) 100%);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      margin-bottom: 20px;
    }
    .logo svg { width: 26px; height: 26px; }
    h1 {
      font-size: 1.35rem;
      font-weight: 650;
      letter-spacing: -0.02em;
      margin-bottom: 6px;
    }
    .status {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.85rem;
      color: var(--accent-green);
      font-weight: 500;
      margin-bottom: 16px;
    }
    .status-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--accent-green);
      box-shadow: 0 0 0 3px rgba(32, 166, 83, 0.2);
    }
    p {
      font-size: 0.95rem;
      color: var(--text-secondary);
      line-height: 1.5;
      margin-bottom: 20px;
    }
    .products {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      justify-content: center;
      margin-bottom: 24px;
    }
    .pill {
      font-size: 0.72rem;
      font-weight: 600;
      letter-spacing: 0.03em;
      padding: 0.25rem 0.55rem;
      border-radius: 999px;
      background: var(--primary-tint);
      color: var(--primary-deep);
    }
    html.dark .pill { color: #c5c6f5; }
    .pill.green {
      background: rgba(32, 166, 83, 0.12);
      color: var(--accent-green);
    }
    .actions {
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    a.btn {
      display: block;
      text-decoration: none;
      padding: 12px 18px;
      border-radius: 10px;
      font-size: 0.9rem;
      font-weight: 550;
      transition: background 0.15s, transform 0.1s;
    }
    a.btn:active { transform: scale(0.98); }
    a.btn-primary {
      background: var(--primary);
      color: #fff;
    }
    a.btn-primary:hover { background: var(--primary-deep); }
    a.btn-secondary {
      background: var(--primary-tint);
      color: var(--primary-deep);
    }
    html.dark a.btn-secondary { color: #c5c6f5; }
    a.btn-secondary:hover { filter: brightness(0.97); }
    .footer {
      margin-top: 28px;
      font-size: 0.75rem;
      color: var(--text-secondary);
    }
  </style>
</head>
<body>
  <div class="card">
    <button class="theme-btn" id="themeBtn" title="Toggle day / night" type="button">☾</button>
    <div class="logo" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>
        <circle cx="9" cy="7" r="4"/>
        <path d="M23 21v-2a4 4 0 0 0-3-3.87"/>
        <path d="M16 3.13a4 4 0 0 1 0 7.75"/>
      </svg>
    </div>
    <h1>Collab Accounts</h1>
    <div class="status">
      <span class="status-dot"></span>
      API is running
    </div>
    <p>Central identity for Editor, Project, Teams, Meet and future Collab tools.</p>
    <div class="products">
      <span class="pill">Editor</span>
      <span class="pill">Project</span>
      <span class="pill">Teams</span>
      <span class="pill green">Meet</span>
    </div>
    <div class="actions">
      <a class="btn btn-primary" href="/docs">Open API docs</a>
      <a class="btn btn-secondary" href="/health">Health check</a>
    </div>
    <div class="footer">accounts.collab.name.ng</div>
  </div>
  <script>
    (function () {
      var key = 'accounts-theme';
      var root = document.documentElement;
      var btn = document.getElementById('themeBtn');
      function apply(t) {
        if (t === 'dark') root.classList.add('dark');
        else root.classList.remove('dark');
        btn.textContent = t === 'dark' ? '☀' : '☾';
      }
      var saved = localStorage.getItem(key);
      if (!saved && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) saved = 'dark';
      apply(saved === 'dark' ? 'dark' : 'light');
      btn.addEventListener('click', function () {
        var next = root.classList.contains('dark') ? 'light' : 'dark';
        localStorage.setItem(key, next);
        apply(next);
      });
    })();
  </script>
</body>
</html>"""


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

    user = User(
        email=email,
        password_hash=hash_password(body.password),
        display_name=body.display_name.strip(),
        username=body.username,
        date_of_birth=body.date_of_birth,
        phone=(body.phone or None),
        country=(body.country or None),
        school=(body.school or None),
    )
    db.add(user)
    try:
        db.commit()
        db.refresh(user)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Email or username already exists")

    # Grant every product marked default=True in the suite catalog
    ensure_default_products(db, user)

    return _issue_tokens(response, user, db, request)


@app.post("/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    email = body.email.lower().strip()
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")

    return _issue_tokens(response, user, db, request)


@app.post("/auth/refresh", response_model=TokenResponse)
def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    raw = request.cookies.get("refresh_token")
    if not raw:
        # also accept body
        try:
            data = request._json if hasattr(request, "_json") else None
        except Exception:
            data = None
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
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _user_out(user, db)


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
        user.avatar_url = body.avatar_url or None
    if body.bio is not None:
        user.bio = body.bio

    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    return _user_out(user, db)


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
    revoke_all_refresh_tokens(db, user.id)
    db.commit()
    return {"ok": True}


# ---------- Password reset (token only – wire email later) ----------

@app.post("/auth/password-reset/request")
def password_reset_request(body: PasswordResetRequest, db: Session = Depends(get_db)):
    """Always returns ok (do not leak whether email exists)."""
    email = body.email.lower().strip()
    user = db.query(User).filter(User.email == email).first()
    if user:
        raw = secrets.token_urlsafe(32)
        row = PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=datetime.now(timezone.utc).replace(microsecond=0)
            + __import__("datetime").timedelta(hours=1),
        )
        db.add(row)
        db.commit()
        # TODO: send email with link containing `raw`
        # For now log it so you can test
        print(f"[password-reset] token for {email}: {raw}")
    return {"ok": True, "message": "If that email exists, a reset link was sent"}


@app.post("/auth/password-reset/confirm")
def password_reset_confirm(body: PasswordResetConfirm, db: Session = Depends(get_db)):
    th = hash_token(body.token)
    row = (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.token_hash == th,
            PasswordResetToken.used == False,  # noqa: E712
        )
        .first()
    )
    if not row or row.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Invalid or expired token")

    user = db.query(User).filter(User.id == row.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail="Invalid token")

    user.password_hash = hash_password(body.new_password)
    user.updated_at = datetime.now(timezone.utc)
    row.used = True
    revoke_all_refresh_tokens(db, user.id)
    db.commit()
    return {"ok": True}


# ---------- Product catalog + access ----------

@app.get("/auth/products/catalog")
def products_catalog():
    """
    Public suite catalog.
    `default: true`  → auto-granted to every account.
    `default: false` → invite / admin only (not given to all users).
    """
    return {"products": catalog_public(), "defaults": default_slugs()}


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
