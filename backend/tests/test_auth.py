from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    hash_password,
)
from app.db import SessionLocal, init_db
from app.models import User
from app.routers.auth import refresh
from app.schemas import RefreshTokenRequest


def test_access_and_refresh_tokens_have_distinct_types() -> None:
    access_payload = decode_access_token(create_access_token("user-id"))
    refresh_payload = decode_refresh_token(create_refresh_token("user-id"))
    assert access_payload["type"] == "access"
    assert refresh_payload["type"] == "refresh"
    with pytest.raises(jwt.InvalidTokenError):
        decode_refresh_token(create_access_token("user-id"))


@pytest.mark.asyncio
async def test_refresh_rejects_disabled_user_and_returns_rotated_tokens() -> None:
    await init_db()
    email = f"refresh-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash=hash_password("refresh-password"), display_name="Refresh test")
        session.add(user)
        await session.flush()

        token_response = await refresh(RefreshTokenRequest(refresh_token=create_refresh_token(user.id)), session)
        assert token_response.access_token
        assert token_response.refresh_token
        assert decode_access_token(token_response.access_token)["sub"] == user.id
        assert decode_refresh_token(token_response.refresh_token)["sub"] == user.id

        user.status = "disabled"
        await session.commit()
        with pytest.raises(HTTPException) as error:
            await refresh(RefreshTokenRequest(refresh_token=token_response.refresh_token), session)
        assert error.value.status_code == 401

        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
