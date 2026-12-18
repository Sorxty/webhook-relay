"""Webhook imzalama ve imza doğrulama yardımcıları."""

import hashlib
import hmac
import time

SIGNATURE_HEADER = "X-Relay-Signature"


def compute_signature(secret: str, timestamp: int, body: bytes) -> str:
    """'{timestamp}.{govde}' verisinin HMAC-SHA256 hex imzasını hesaplar."""
    signed_payload = f"{timestamp}.".encode("utf-8") + body
    return hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()


def build_signature_header(secret: str, body: bytes, timestamp: int | None = None) -> tuple[int, str]:
    """Unix zaman damgası ve 't=...,v1=...' biçimli imza header değerini üretir."""
    ts = int(time.time()) if timestamp is None else timestamp
    signature = compute_signature(secret, ts, body)
    return ts, f"t={ts},v1={signature}"


def parse_signature_header(header_value: str) -> tuple[int, str] | None:
    """İmza header'ını zaman damgası ve imza çiftine ayrıştırır; geçersizse None döner."""
    parts: dict[str, str] = {}
    for part in header_value.split(","):
        if "=" not in part:
            return None
        key, value = part.split("=", 1)
        parts[key.strip()] = value.strip()
    if "t" not in parts or "v1" not in parts:
        return None
    try:
        return int(parts["t"]), parts["v1"]
    except ValueError:
        return None


def verify_signature(
    secret: str,
    header_value: str,
    body: bytes,
    tolerance_seconds: int | None = None,
    now: int | None = None,
) -> bool:
    """İmza header'ını sabit zamanlı karşılaştırmayla doğrular."""
    parsed = parse_signature_header(header_value)
    if parsed is None:
        return False
    timestamp, provided = parsed
    if tolerance_seconds is not None:
        current = int(time.time()) if now is None else now
        if abs(current - timestamp) > tolerance_seconds:
            return False
    expected = compute_signature(secret, timestamp, body)
    return hmac.compare_digest(expected, provided)
