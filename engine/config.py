"""Engine settings, loaded from environment variables and .env."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "local"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://engine:engine@localhost:5436/mail_engine"
    redis_url: str = "redis://localhost:6381/0"

    # Any S3-compatible storage (SeaweedFS locally).
    s3_endpoint: str = "localhost:9100"
    s3_access_key: str = "engine"
    s3_secret_key: str = "engine-secret"
    s3_bucket: str = "mail"
    s3_secure: bool = False

    # Addresses at this domain are inboxes here; every other address goes to the relay.
    mail_domain: str = "mail.test"
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 2525
    max_message_bytes: int = 25 * 1024 * 1024
    relay_host: str = "localhost"
    relay_port: int = 1025
    # Local convenience: copy received emails to the relay (Mailpit) so it shows both sides.
    mirror_inbound_to_relay: bool = False

    api_key: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
