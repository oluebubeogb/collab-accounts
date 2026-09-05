from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Depends, HTTPException, status, Response, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.database import get_db, init_db
from app.models import User, ProductAccess, PasswordResetToken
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
    description="Central identity service for Collab Workspace (Editor, Project, Teams, …)",
    version="1.0.0",
    lifespan=lifespan,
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
    products = [p.product for p in user.product_access]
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


# ---------- Health ----------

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

    # Grant access to all current products by default
    for product in ("editor", "project", "teams"):
        db.add(ProductAccess(user_id=user.id, product=product, role="member"))
    db.commit()
    db.refresh(user)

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


# ---------- Product access (for admin / internal use) ----------

@app.get("/auth/products")
def my_products(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"product": p.product, "role": p.role} for p in user.product_access]


@app.post("/auth/products", status_code=201)
def grant_product(
    body: GrantProductAccess,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # For now any authenticated user can only grant to themselves.
    # Later restrict to admin.
    existing = (
        db.query(ProductAccess)
        .filter(ProductAccess.user_id == user.id, ProductAccess.product == body.product)
        .first()
    )
    if existing:
        existing.role = body.role
    else:
        db.add(ProductAccess(user_id=user.id, product=body.product, role=body.role))
    db.commit()
    return {"ok": True}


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
