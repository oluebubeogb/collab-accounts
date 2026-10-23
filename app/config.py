from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://accounts:accounts@localhost:5432/accounts"
    secret_key: str = "dev-secret-change-me"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30

    cookie_domain: str = ""          # e.g. .collab.name.ng
    cookie_secure: bool = True
    cookie_samesite: str = "lax"     # lax | strict | none

    cors_origins: str = "http://localhost:3000,http://localhost:5173,http://localhost:8008,http://localhost:1880"
    # Optional regex for extra allowed CORS origins. If empty and COOKIE_DOMAIN is set,
    # every https subdomain of COOKIE_DOMAIN is allowed automatically.
    cors_origin_regex: str = ""

    # Extra hosts suite apps may be sent back to after login (comma separated).
    # Hosts from CORS_ORIGINS, the product catalog and *.COOKIE_DOMAIN are always allowed.
    allowed_redirect_hosts: str = ""

    # Optional email (can be empty for now)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    email_from: str = "noreply@collab.name.ng"
    app_url: str = "https://accounts.collab.name.ng"

    # Profile pictures (256px WebP). Local disk by default; S3 when S3_BUCKET is set.
    avatar_dir: str = "/app/data/avatars"
    avatar_max_mb: int = 8
    # Public base URL for locally stored avatars, e.g. https://accounts.collab.name.ng
    # (empty = derived from the request, honouring X-Forwarded-* via --proxy-headers)
    avatar_base_url: str = ""
    s3_bucket: str = ""
    s3_prefix: str = "avatars"
    s3_endpoint: str = ""
    s3_region: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_public_url: str = ""   # CDN / public bucket URL, e.g. https://cdn.collab.name.ng

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @property
    def cookie_parent_domain(self) -> str:
        return (self.cookie_domain or "").strip().lstrip(".").lower()

    @property
    def effective_cors_origin_regex(self) -> str | None:
        if self.cors_origin_regex.strip():
            return self.cors_origin_regex.strip()
        parent = self.cookie_parent_domain
        if parent:
            import re as _re
            return r"https://([a-z0-9-]+\.)*" + _re.escape(parent)
        return None

    @property
    def allowed_redirect_hosts_list(self) -> list[str]:
        return [h.strip().lower() for h in self.allowed_redirect_hosts.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
