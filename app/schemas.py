from datetime import datetime
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
import re


# ---------- Auth ----------

class SignupRequest(BaseModel):
    """
    Signup used by BOTH the Accounts landing page and suite apps (Teams, Editor, …).

    The landing page always sends display_name + username + phone, but suite apps
    were built against the earlier, smaller contract (email + password + name),
    so username / phone are optional here and `full_name` / `name` are accepted
    as aliases for `display_name`. The landing form still requires them in the UI.
    """
    email: EmailStr
    password: str = Field(min_length=5, max_length=128)
    display_name: str = Field(min_length=1, max_length=120, description="Full name")
    username: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32, description="Phone number")
    date_of_birth: str | None = Field(default=None, description="YYYY-MM-DD")
    country: str | None = Field(default=None, max_length=80)
    school: str | None = Field(default=None, max_length=160)

    @model_validator(mode="before")
    @classmethod
    def _accept_app_aliases(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("display_name"):
                for alias in ("full_name", "fullName", "name", "displayName"):
                    if data.get(alias):
                        data["display_name"] = data[alias]
                        break
            if not data.get("display_name") and isinstance(data.get("email"), str) and "@" in data["email"]:
                data["display_name"] = data["email"].split("@")[0]
        return data

    @field_validator("username")
    @classmethod
    def username_format(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_-]{2,62}$", v):
            raise ValueError("Username must be 3–63 chars, start with letter/number, only a-z 0-9 _ -")
        return v

    @field_validator("phone")
    @classmethod
    def phone_format(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip()
        # Allow + and digits / spaces / dashes
        cleaned = re.sub(r"[\s\-()]", "", v)
        if not re.match(r"^\+?[0-9]{7,15}$", cleaned):
            raise ValueError("Phone must be 7–15 digits, optional leading +")
        return cleaned

    @field_validator("date_of_birth")
    @classmethod
    def dob_format(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("date_of_birth must be YYYY-MM-DD")
        return v


class LoginRequest(BaseModel):
    """
    Login with email OR username.

    The landing page sends `login`; suite apps (e.g. Teams `accounts_login`) send
    `email` — the original contract. Accept every common field name so both work.
    """
    login: str = Field(min_length=1, max_length=255, description="Email or username")
    password: str

    @model_validator(mode="before")
    @classmethod
    def _accept_app_aliases(cls, data):
        if isinstance(data, dict) and not data.get("login"):
            data = dict(data)
            for alias in ("email", "username", "identifier", "email_or_username", "user"):
                if isinstance(data.get(alias), str) and data[alias].strip():
                    data["login"] = data[alias]
                    break
        return data


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: "UserOut"


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class EmailVerifyRequest(BaseModel):
    code: str = Field(min_length=3, max_length=16, description="5-letter verification code")


class EmailVerifyResend(BaseModel):
    email: EmailStr | None = None  # optional if already logged in


# ---------- User ----------

class UserOut(BaseModel):
    id: str
    email: str
    display_name: str
    username: str | None
    date_of_birth: str | None
    phone: str | None
    country: str | None
    school: str | None
    bio: str
    avatar_color: str
    avatar_url: str | None
    role: str
    email_verified: bool
    is_active: bool
    created_at: datetime
    products: list[str] = []

    model_config = {"from_attributes": True}


class UserUpdate(BaseModel):
    """Any tool can send a partial update. Only provided fields are changed."""
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    username: str | None = Field(default=None, max_length=64)
    date_of_birth: str | None = None
    phone: str | None = None
    country: str | None = Field(default=None, max_length=80)
    school: str | None = Field(default=None, max_length=160)
    bio: str | None = Field(default=None, max_length=2000)
    avatar_color: str | None = None
    avatar_url: str | None = None

    @field_validator("username")
    @classmethod
    def username_format(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_-]{2,62}$", v):
            raise ValueError("Username must be 3–63 chars, start with letter/number, only a-z 0-9 _ -")
        return v

    @field_validator("date_of_birth")
    @classmethod
    def dob_format(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        v = v.strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("date_of_birth must be YYYY-MM-DD")
        return v


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(min_length=5, max_length=128)


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    code: str = Field(min_length=3, max_length=16, description="5-letter reset code")
    new_password: str = Field(min_length=5, max_length=128)


# ---------- Product access ----------

class ProductAccessOut(BaseModel):
    product: str
    role: str

    model_config = {"from_attributes": True}


class GrantProductAccess(BaseModel):
    """Grant access to a suite product. Non-default products are not auto-granted."""
    product: str  # slug from /auth/products/catalog (or any future slug)
    role: str = "member"


TokenResponse.model_rebuild()
