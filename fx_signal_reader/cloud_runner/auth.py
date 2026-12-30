"""Authentication helpers for Cloud Runner HTTP endpoints."""

from __future__ import annotations

import hmac
from typing import Any, Callable


class AuthError(Exception):
    """Authentication or authorization failure mapped to an HTTP status code."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = int(status_code)
        self.message = str(message)
        super().__init__(self.message)


def _default_oidc_verifier(token: str, expected_audience: str) -> dict[str, Any]:
    """Lazily import google-auth and verify a Google-signed OIDC token."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(
        token,
        google_requests.Request(),
        expected_audience,
    )


def verify_oidc_token(
    authorization_header: str | None,
    expected_audience: str,
    allowed_email: str | None = None,
    *,
    token_verifier: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify a Bearer OIDC token from an HTTP Authorization header.

    Raises:
        AuthError(401, ...): If the header is missing/malformed, the audience is
            invalid, or token verification fails.
        AuthError(403, ...): If ``allowed_email`` is configured and the token's
            ``email`` does not match or is explicitly unverified.
    """
    audience = str(expected_audience or "").strip()
    if not audience:
        raise AuthError(401, "Expected OIDC audience is not configured.")

    if not authorization_header or not isinstance(authorization_header, str):
        raise AuthError(401, "Missing Authorization header.")

    parts = authorization_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthError(401, "Malformed Authorization Bearer header.")

    token = parts[1]
    verifier = token_verifier if token_verifier is not None else _default_oidc_verifier

    try:
        claims = verifier(token, audience)
    except AuthError:
        raise
    except Exception as exc:
        raise AuthError(401, f"Invalid OIDC token: {exc}") from exc

    if not isinstance(claims, dict):
        raise AuthError(401, "Invalid OIDC token claims payload.")

    token_audience = claims.get("aud")
    if token_audience is not None and token_audience != audience:
        raise AuthError(401, "OIDC token audience mismatch.")

    if allowed_email is not None:
        expected_email = allowed_email.strip()
        if expected_email:
            email = claims.get("email")
            email_verified = bool(claims.get("email_verified", True))
            if email != expected_email or not email_verified:
                raise AuthError(403, "OIDC token email is not authorized.")

    return claims


def verify_telegram_secret(header_value: str | None, expected_secret: str) -> bool:
    """Return True only when both Telegram webhook secrets are non-empty and match."""
    if not header_value or not expected_secret:
        return False
    actual = str(header_value)
    expected = str(expected_secret)
    if not actual.strip() or not expected.strip():
        return False
    return hmac.compare_digest(actual, expected)


def is_authorized_chat(
    chat_id: str | int | None,
    allowed_chat_id: str | int | None,
) -> bool:
    """Return True only when both chat IDs normalize to matching non-empty strings."""
    if chat_id is None or allowed_chat_id is None:
        return False
    actual = str(chat_id).strip()
    expected = str(allowed_chat_id).strip()
    if not actual or not expected:
        return False
    return hmac.compare_digest(actual, expected)


__all__ = [
    "AuthError",
    "is_authorized_chat",
    "verify_oidc_token",
    "verify_telegram_secret",
]
