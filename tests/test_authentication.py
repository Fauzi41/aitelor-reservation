"""Tests for synthetic authentication and tenant session isolation."""

import pytest

from app.auth.authentication import (
    AuthenticationError,
    AuthorizationError,
    authenticate_bearer_header,
    authenticate_token,
    build_session_key,
    require_venue_access,
)


def test_token_a_resolves_to_tenant_a_and_venues_a1_a2() -> None:
    auth = authenticate_token("token-A")
    assert auth.tenant_id == "A"
    assert auth.account_id == "account-A"
    assert auth.allowed_venues == ("A1", "A2")
    assert auth.can_access_venue("A1")
    assert auth.can_access_venue("A2")
    assert not auth.can_access_venue("B1")


def test_token_b_resolves_to_tenant_b_and_venue_b1() -> None:
    auth = authenticate_token("token-B")
    assert auth.tenant_id == "B"
    assert auth.account_id == "account-B"
    assert auth.allowed_venues == ("B1",)
    assert auth.can_access_venue("B1")
    assert not auth.can_access_venue("A1")
    assert not auth.can_access_venue("A2")


def test_invalid_or_missing_tokens_fail_without_echoing_secret() -> None:
    secret_attempt = "token-SUPER-SECRET-999"
    with pytest.raises(AuthenticationError) as exc_info:
        authenticate_token(secret_attempt)
    assert secret_attempt not in str(exc_info.value)

    with pytest.raises(AuthenticationError):
        authenticate_token("")

    with pytest.raises(AuthenticationError):
        authenticate_token(None)


def test_bearer_header_authentication() -> None:
    auth = authenticate_bearer_header("Bearer token-A")
    assert auth.tenant_id == "A"

    for bad_header in (None, "", "Basic token-A", "Bearer ", "token-A"):
        with pytest.raises(AuthenticationError):
            authenticate_bearer_header(bad_header)


def test_require_venue_access_enforces_tenant_boundary() -> None:
    auth_a = authenticate_token("token-A")
    require_venue_access(auth_a, "A1")
    require_venue_access(auth_a, "A2")

    with pytest.raises(AuthorizationError):
        require_venue_access(auth_a, "B1")


def test_session_key_isolates_tenants_even_with_identical_or_crafted_session_ids() -> None:
    auth_a = authenticate_token("token-A")
    auth_b = authenticate_token("token-B")

    key_a = build_session_key(auth_a, "session-001")
    key_b = build_session_key(auth_b, "session-001")
    assert key_a != key_b

    forged_key = build_session_key(auth_a, "B|account-B|session-001")
    assert forged_key != key_b
