"""Uygulama yapılandırması; değerler ortam değişkenlerinden ve .env dosyasından okunur."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Ortam değişkenlerinden yüklenen ayarlar."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://relay:relay@localhost:5432/webhook_relay"
    test_database_url: str | None = None
    max_body_bytes: int = 1024 * 1024
    rate_limit_per_second: int = 20
    webhook_timeout_seconds: float = 10.0
    worker_poll_interval_seconds: float = 0.5
    cleanup_interval_seconds: int = 3600
    stale_processing_seconds: int = 120
    inbox_ttl_days: int = 7
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    """Ayarları tek seferlik önbellekle döndürür."""
    return Settings()
