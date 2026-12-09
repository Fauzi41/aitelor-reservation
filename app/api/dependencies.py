"""FastAPI dependency providers for authentication and shared assistant service."""

from __future__ import annotations

from fastapi import Header, HTTPException, Request, status

from app.agent.assistant import ReservationAssistant
from app.auth.authentication import AuthenticationError, authenticate_bearer_header
from app.core.schemas import AuthContext, BookingFailureMode


def get_auth_context(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthContext:
    """Authenticate every protected HTTP request via Authorization Bearer token."""
    try:
        return authenticate_bearer_header(authorization)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def get_assistant(request: Request) -> ReservationAssistant:
    """Return the shared ReservationAssistant instance attached to FastAPI app state."""
    return request.app.state.assistant


def get_synthetic_failure_mode(
    request: Request,
    failure_mode: str | None = Header(default=None, alias="X-Synthetic-Failure-Mode"),
) -> BookingFailureMode | None:
    """Allow local test harness failure injection only when APP_ENV is 'local'."""
    if not failure_mode or getattr(request.app.state, "app_env", "local") != "local":
        return None
    try:
        return BookingFailureMode(failure_mode.strip().lower())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unsupported X-Synthetic-Failure-Mode header value.",
        ) from exc
