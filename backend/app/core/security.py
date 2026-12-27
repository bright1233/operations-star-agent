from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
from pwdlib import PasswordHash

from app.core.config import settings

password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)


def _create_token(subject: str, token_type: str, lifetime: timedelta, token_version: int = 0) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "type": token_type,
        "jti": str(uuid4()),
        "ver": int(token_version),
        "iat": now,
        "exp": now + lifetime,
    }
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


def create_access_token(subject: str, expires_minutes: int | None = None, *, token_version: int = 0) -> str:
    expires = expires_minutes or settings.access_token_minutes
    return _create_token(subject, "access", timedelta(minutes=expires), token_version)


def create_refresh_token(subject: str, expires_days: int | None = None, *, token_version: int = 0) -> str:
    expires = expires_days or settings.refresh_token_days
    return _create_token(subject, "refresh", timedelta(days=expires), token_version)


def _decode_token(token: str, expected_type: str) -> dict[str, Any]:
    payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    # Tokens issued before the type claim was introduced remain valid as access tokens.
    actual_type = payload.get("type", "access")
    if actual_type != expected_type:
        raise jwt.InvalidTokenError("Invalid token type")
    return payload


def decode_access_token(token: str) -> dict[str, Any]:
    return _decode_token(token, "access")


def decode_refresh_token(token: str) -> dict[str, Any]:
    return _decode_token(token, "refresh")
