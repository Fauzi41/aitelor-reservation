"""Synthetic bearer token authentication and tenant isolation boundaries."""

from __future__ import annotations

import hmac

from app.core.schemas import AuthContext


class AuthenticationError(Exception):
    """Raised when a request lacks a valid synthetic authentication token."""


class AuthorizationError(Exception):
    """Raised when an authenticated caller requests an unauthorized venue or resource."""


_TOKEN_REGISTRY: dict[str, AuthContext] = {
    "token-A": AuthContext(
        account_id="account-A",
        tenant_id="A",
        allowed_venues=("A1", "A2"),
    ),
    "token-B": AuthContext(
        account_id="account-B",
        tenant_id="B",
        allowed_venues=("B1",),
    ),
}


def authenticate_token(token: str | None) -> AuthContext:
    """Resolve a synthetic token to an immutable AuthContext.

    Never echoes the raw token in error messages.
    """
    if not token or not isinstance(token, str):
        raise AuthenticationError("Missing authentication token.")

    cleaned = token.strip()
    for registered_token, context in _TOKEN_REGISTRY.items():
        if hmac.compare_digest(cleaned, registered_token):
            return context

    raise AuthenticationError("Invalid authentication token.")


def authenticate_bearer_header(authorization: str | None) -> AuthContext:
    """Parse and authenticate an HTTP Authorization Bearer header."""
    if not authorization:
        raise AuthenticationError("Missing Authorization header.")

    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("Authorization header must use Bearer token format.")

    return authenticate_token(parts[1])


def require_venue_access(auth: AuthContext, venue_id: str) -> None:
    """Assert that the authenticated tenant owns the target venue."""
    if not auth.can_access_venue(venue_id):
        raise AuthorizationError(f"Tenant '{auth.tenant_id}' is not authorized to access venue.")


def build_session_key(auth: AuthContext, session_id: str) -> str:
    """Construct a collision-free session storage key isolated by tenant and account.

    Tenant and account IDs never contain '|', so caller-controlled session_id values
    cannot forge or collide with another tenant's session key.
    """
    return f"{auth.tenant_id}|{auth.account_id}|{session_id}"
