"""İmza hesaplama, doğrulama ve giden header hazırlama testleri."""

import hashlib
import hmac

from app.services.deliveries import build_outbound_headers
from app.signatures import (
    SIGNATURE_HEADER,
    build_signature_header,
    compute_signature,
    parse_signature_header,
    verify_signature,
)

SECRET = "super-secret-key"
BODY = b'{"event":"payment.succeeded","amount":150}'


def test_compute_signature_matches_reference_implementation() -> None:
    """İmza, '{zaman}.{govde}' üzerinden bağımsız HMAC-SHA256 hesabıyla aynıdır."""
    timestamp = 1700000000
    expected = hmac.new(
        SECRET.encode(), f"{timestamp}.".encode() + BODY, hashlib.sha256
    ).hexdigest()
    assert compute_signature(SECRET, timestamp, BODY) == expected


def test_build_signature_header_format() -> None:
    """Header değeri 't=zaman,v1=imza' biçiminde üretilir."""
    timestamp, header_value = build_signature_header(SECRET, BODY, timestamp=1700000000)
    assert timestamp == 1700000000
    assert header_value == f"t=1700000000,v1={compute_signature(SECRET, 1700000000, BODY)}"


def test_verify_signature_accepts_valid_signature() -> None:
    """Geçerli imza doğrulanır."""
    _, header_value = build_signature_header(SECRET, BODY, timestamp=1700000000)
    assert verify_signature(SECRET, header_value, BODY) is True


def test_verify_signature_rejects_tampered_body() -> None:
    """Gövde değiştiğinde imza geçersiz olur."""
    _, header_value = build_signature_header(SECRET, BODY, timestamp=1700000000)
    assert verify_signature(SECRET, header_value, BODY + b" ") is False


def test_verify_signature_rejects_wrong_secret() -> None:
    """Yanlış secret ile imza doğrulanmaz."""
    _, header_value = build_signature_header(SECRET, BODY, timestamp=1700000000)
    assert verify_signature("baska-secret", header_value, BODY) is False


def test_verify_signature_rejects_malformed_header() -> None:
    """Bozuk veya eksik header reddedilir."""
    assert verify_signature(SECRET, "bozuk", BODY) is False
    assert verify_signature(SECRET, "t=1700000000", BODY) is False
    assert verify_signature(SECRET, "t=abc,v1=deadbeef", BODY) is False
    assert parse_signature_header("t=1,v1=abc") == (1, "abc")


def test_verify_signature_tolerance_check() -> None:
    """Zaman toleransı dışındaki imzalar reddedilir."""
    _, header_value = build_signature_header(SECRET, BODY, timestamp=1700000000)
    assert verify_signature(SECRET, header_value, BODY, tolerance_seconds=300, now=1700000100) is True
    assert verify_signature(SECRET, header_value, BODY, tolerance_seconds=300, now=1700000401) is False


def test_build_outbound_headers_sets_signature_and_strips_hop_headers() -> None:
    """Giden header'larda imza ve orijinal içerik korunur; hop-by-hop header'lar atılır."""
    original = {
        "content-type": "application/json",
        "x-custom": "deger",
        "host": "localhost:8000",
        "content-length": "42",
        "connection": "keep-alive",
        "x-relay-signature": "t=1,v1=sahte",
    }
    headers = build_outbound_headers(original, SECRET, BODY, 1700000000)

    assert headers["content-type"] == "application/json"
    assert headers["x-custom"] == "deger"
    assert "host" not in headers
    assert "content-length" not in headers
    assert "connection" not in headers
    assert headers[SIGNATURE_HEADER] == build_signature_header(SECRET, BODY, 1700000000)[1]
    assert verify_signature(SECRET, headers[SIGNATURE_HEADER], BODY) is True
