"""
Who is calling (spec §55).

A request is made by a `Principal`: an account (`user_id`) inside a workspace
(`workspace_id`). There are two ways to be one:

* **A token from the AI assistant.** The assistant signs a short-lived JWT for
  every request it forwards (HS256, shared secret). Its `sub` and `workspace_id`
  name the person and the workspace on the assistant's side; the store maps the
  pair to an account here (`Repository.resolve_identity`). Accounts are never
  merged by email: the same address in two workspaces, or from two issuers, is two
  accounts.
* **Development.** With `AUTH_MODE=dev` and *no* token, the request is the single
  development owner. A token that is present but does not verify is refused in
  every mode — nothing falls back to the development owner because a signature
  was wrong.

Standalone sign-in (Google OIDC) will be a third way to become a Principal; the
identity table already has the provider column it needs.
"""

from dataclasses import dataclass

import jwt

from app.core.config import Settings
from app.core.errors import AccessDeniedError, AuthenticationError

#: Pinned: a token's header never chooses the algorithm (no `none`, no RS/HS swap).
ALGORITHM = "HS256"

#: Longest accepted `sub` / `workspace_id`, matching the identity table's columns.
MAX_SUBJECT_LENGTH = 200
MAX_WORKSPACE_LENGTH = 128

DEV_PROVIDER = "dev"


@dataclass(frozen=True)
class Principal:
    user_id: str
    workspace_id: str
    #: Who vouched for this identity: the token's issuer, or `dev`.
    provider: str
    subject: str
    email: str | None = None


@dataclass(frozen=True)
class TokenClaims:
    issuer: str
    subject: str
    workspace_id: str
    email: str | None


def bearer_token(header: str) -> str:
    """The token in `Authorization: Bearer <token>`; anything else is refused."""
    scheme, _, token = header.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        raise AuthenticationError("Invalid authorization header")
    return token


def verify_assistant_token(token: str, settings: Settings) -> TokenClaims:
    """
    The claims of a token the AI assistant signed, or `AuthenticationError`.

    Every failure says the same thing to the caller. Which check failed is for the
    log, not for whoever is probing.
    """
    secret = settings.assistant_jwt_secret.get_secret_value()
    if not secret:
        raise AuthenticationError("Invalid token")
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=settings.jwt_audience,
            issuer=settings.assistant_jwt_issuer,
            leeway=settings.jwt_leeway_seconds,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as error:
        raise AuthenticationError("Invalid token") from error

    lifetime = claims["exp"] - claims["iat"]
    if not isinstance(lifetime, int | float) or lifetime > settings.jwt_max_lifetime_seconds:
        raise AuthenticationError("Invalid token")

    subject = claims.get("sub")
    workspace_id = claims.get("workspace_id")
    email = claims.get("email")
    if not _identifier(subject, MAX_SUBJECT_LENGTH) or not _identifier(
        workspace_id, MAX_WORKSPACE_LENGTH
    ):
        raise AuthenticationError("Invalid token")
    if email is not None and (not isinstance(email, str) or len(email) > 320):
        raise AuthenticationError("Invalid token")

    return TokenClaims(
        issuer=claims["iss"],
        subject=subject,
        workspace_id=workspace_id,
        email=email or None,
    )


def ensure_allowed(principal: Principal, settings: Settings) -> None:
    """The pilot's allow-list: a listed workspace or a listed subject gets in."""
    workspaces = settings.access_allowed_workspaces
    subjects = settings.access_allowed_subjects
    if not workspaces and not subjects:
        # Only possible locally: shared environments refuse to start without a list.
        return
    if principal.workspace_id in workspaces or principal.subject in subjects:
        return
    raise AccessDeniedError("AI Recruiter is not enabled for this account")


def _identifier(value: object, max_length: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= max_length and value.strip() == value
