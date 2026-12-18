"""API giriş/çıkış Pydantic şemaları."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InboxCreate(BaseModel):
    """Yeni kutu oluşturma isteği."""

    name: str = Field(min_length=1, max_length=200)
    destination_url: str | None = Field(default=None, max_length=2048)
    secret: str | None = Field(default=None, min_length=8, max_length=128)
    expires_at: datetime | None = None

    @field_validator("destination_url")
    @classmethod
    def validate_destination_url(cls, value: str | None) -> str | None:
        """Hedef adresin http(s) şemasına sahip olmasını doğrular."""
        if value is None or value == "":
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("destination_url http:// veya https:// ile başlamalı")
        return value


class InboxUpdate(BaseModel):
    """Kutu güncelleme isteği; yalnızca verilen alanlar değişir."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    destination_url: str | None = Field(default=None, max_length=2048)
    secret: str | None = Field(default=None, min_length=8, max_length=128)
    active: bool | None = None
    expires_at: datetime | None = None

    @field_validator("destination_url")
    @classmethod
    def validate_destination_url(cls, value: str | None) -> str | None:
        """Hedef adresin http(s) şemasına sahip olmasını doğrular."""
        if value is None or value == "":
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("destination_url http:// veya https:// ile başlamalı")
        return value


class InboxOut(BaseModel):
    """Kutu liste öğesi."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    active: bool
    destination_url: str | None
    created_at: datetime
    expires_at: datetime | None


class InboxDetail(InboxOut):
    """Kutu detayı; imza doğrulaması için secret da döner."""

    secret: str | None


class DeliverySummary(BaseModel):
    """İstek listesinde görünen en güncel iletim özeti."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    attempts: int
    last_status_code: int | None
    last_error: str | None
    next_attempt_at: datetime | None


class CapturedRequestOut(BaseModel):
    """Yakalanan istek çıktısı."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    inbox_id: uuid.UUID
    method: str
    headers: dict[str, str]
    query: str
    body: str
    body_size: int
    content_type: str | None
    source_ip: str | None
    received_at: datetime
    delivery: DeliverySummary | None = None


class CapturedRequestPage(BaseModel):
    """Sayfalı yakalanan istek listesi."""

    items: list[CapturedRequestOut]
    total: int
    limit: int
    offset: int


class DeliveryOut(BaseModel):
    """İletim kaydı çıktısı."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    request_id: uuid.UUID
    inbox_id: uuid.UUID
    destination_url: str
    status: str
    attempts: int
    last_status_code: int | None
    last_error: str | None
    duration_ms: int | None
    next_attempt_at: datetime | None
    created_at: datetime
    updated_at: datetime
    request_method: str | None = None


class DeliveryPage(BaseModel):
    """Sayfalı iletim listesi."""

    items: list[DeliveryOut]
    total: int
    limit: int
    offset: int


class DeliveryAttemptOut(BaseModel):
    """Tek iletim denemesi çıktısı."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    attempt_number: int
    correlation_id: str
    status_code: int | None
    error: str | None
    duration_ms: int | None
    success: bool
    attempted_at: datetime


class HookAccepted(BaseModel):
    """Hook yakalama yanıtı."""

    status: Literal["captured"] = "captured"
    request_id: uuid.UUID
    delivery_id: uuid.UUID | None = None


class HealthOut(BaseModel):
    """Health endpoint yanıtı."""

    status: str
    database: str
