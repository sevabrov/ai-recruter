"""
Accounts for the tests that need more than the development owner.

`token()` signs what the AI assistant would send; `auth_settings()` is the app in
`AUTH_MODE=required`, so a request without a token is refused rather than being
the development owner.
"""

import time
from typing import Any

import jwt
from pydantic import SecretStr

from app.core.config import Settings
from tests.conftest import make_settings

SECRET = "test-secret-that-is-long-enough-for-hs256-0123456789"
ISSUER = "ai-assistant"
AUDIENCE = "ai-recruiter"


def token(
    subject: str = "google-sub-anna",
    workspace_id: str = "ws_alpha",
    *,
    email: str | None = "anna@example.com",
    secret: str = SECRET,
    lifetime: int = 60,
    issued_ago: int = 0,
    **overrides: Any,
) -> str:
    now = int(time.time()) - issued_ago
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": subject,
        "workspace_id": workspace_id,
        "iat": now,
        "exp": now + lifetime,
    }
    if email is not None:
        claims["email"] = email
    claims.update(overrides)
    claims = {key: value for key, value in claims.items() if value is not None}
    return jwt.encode(claims, secret, algorithm="HS256")


def headers(subject: str = "google-sub-anna", workspace_id: str = "ws_alpha", **kw) -> dict:
    return {"Authorization": f"Bearer {token(subject, workspace_id, **kw)}"}


def auth_settings(database_url: str, **overrides: Any) -> Settings:
    return make_settings(database_url).model_copy(
        update={
            "auth_mode": "required",
            "assistant_jwt_secret": SecretStr(SECRET),
            "assistant_jwt_issuer": ISSUER,
            "jwt_audience": AUDIENCE,
            **overrides,
        }
    )
