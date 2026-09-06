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

    # Optional email (can be empty for now)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    email_from: str = "noreply@collab.name.ng"
    app_url: str = "https://accounts.collab.name.ng"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
