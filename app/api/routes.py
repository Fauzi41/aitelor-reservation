"""FastAPI REST endpoints delegating all business logic to ReservationAssistant."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from app.agent.assistant import ReservationAssistant
from app.api.dependencies import get_assistant, get_auth_context, get_synthetic_failure_mode
from app.core.config import FIXTURE_BOOKING_DATE, FIXTURE_TIMEZONE
from app.core.schemas import (
    AssistantResponse,
    AuthContext,
    BookingFailureMode,
    ChatRequest,
    SessionSummaryResponse,
    TenantStateResponse,
)
from app.evaluation.runner import (
    EvaluationReport,
    ScenarioReport,
    run_evaluations,
    run_single_evaluation,
)
from app.web.templates_catalog import ChatCaseTemplate, get_chat_case_templates

router = APIRouter()

_UI_INDEX_PATH = Path(__file__).resolve().parents[1] / "web" / "index.html"


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def chat_ui() -> HTMLResponse:
    """Serve the local interactive chat and evaluation workbench."""
    return HTMLResponse(content=_UI_INDEX_PATH.read_text(encoding="utf-8"))


@router.get("/health", tags=["system"])
def health() -> dict[str, str]:
    """Return basic service liveness and synthetic fixture metadata."""
    return {
        "status": "ok",
        "timezone": FIXTURE_TIMEZONE,
        "fixtureDate": FIXTURE_BOOKING_DATE,
    }


@router.get(
    "/templates",
    response_model=list[ChatCaseTemplate],
    response_model_by_alias=True,
    tags=["ui"],
)
def list_templates() -> list[ChatCaseTemplate]:
    """Return single-source chat templates derived from evaluation scenarios."""
    return get_chat_case_templates()


@router.post(
    "/evaluations/run",
    response_model=EvaluationReport,
    tags=["evaluation"],
)
def run_evaluation_suite() -> EvaluationReport:
    """Execute all deterministic evaluation scenarios in isolated in-memory state."""
    return run_evaluations()


@router.post(
    "/evaluations/run/{case_id}",
    response_model=ScenarioReport,
    tags=["evaluation"],
)
def run_evaluation_case(case_id: str) -> ScenarioReport:
    """Execute one isolated evaluation scenario by ID (including scripted eval cases)."""
    result = run_single_evaluation(case_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown evaluation scenario: {case_id}",
        )
    return result


@router.post(
    "/chat",
    response_model=AssistantResponse,
    response_model_by_alias=True,
    tags=["assistant"],
)
def chat(
    payload: ChatRequest,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    assistant: Annotated[ReservationAssistant, Depends(get_assistant)],
    failure_mode: Annotated[BookingFailureMode | None, Depends(get_synthetic_failure_mode)],
) -> AssistantResponse:
    """Send a user message to the tenant-isolated reservation assistant."""
    return assistant.handle_message(
        auth,
        payload.session_id,
        payload.message,
        venue_id=payload.venue_id,
        booking_failure_mode=failure_mode,
    )


@router.get(
    "/state",
    response_model=TenantStateResponse,
    response_model_by_alias=True,
    tags=["sessions"],
)
def get_tenant_state(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    assistant: Annotated[ReservationAssistant, Depends(get_assistant)],
) -> TenantStateResponse:
    """Return trace events, rejections, tool counts, and handoffs for the authenticated tenant."""
    return assistant.get_tenant_state(auth)


@router.get(
    "/sessions/{session_id}",
    response_model=SessionSummaryResponse,
    response_model_by_alias=True,
    tags=["sessions"],
)
def get_session(
    session_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    assistant: Annotated[ReservationAssistant, Depends(get_assistant)],
) -> SessionSummaryResponse:
    """Inspect a session strictly within the authenticated tenant's scope."""
    summary = assistant.get_session_summary(auth, session_id)
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found for authenticated tenant.",
        )
    return summary


@router.post("/sessions/{session_id}/reset", tags=["sessions"])
def reset_session(
    session_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    assistant: Annotated[ReservationAssistant, Depends(get_assistant)],
) -> dict[str, str]:
    """Reset only the authenticated tenant's copy of session_id."""
    assistant.reset_session(auth, session_id)
    return {"status": "reset", "sessionId": session_id}


@router.post("/reset", tags=["system"])
def reset_local_state(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    assistant: Annotated[ReservationAssistant, Depends(get_assistant)],
) -> dict[str, str]:
    """Reset all local synthetic state when authenticated in APP_ENV=local test mode."""
    if getattr(request.app.state, "app_env", "local") != "local":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Global state reset is only allowed in local mode.",
        )
    assistant.repository.reset_all()
    return {"status": "reset", "scope": "all", "requestedByTenant": auth.tenant_id}


@router.post("/knowledge/reload", tags=["system"])
def reload_knowledge(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    assistant: Annotated[ReservationAssistant, Depends(get_assistant)],
) -> dict[str, object]:
    """Reload local knowledge_base.json from disk when authenticated in APP_ENV=local."""
    if getattr(request.app.state, "app_env", "local") != "local":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Knowledge reload is only allowed in local mode.",
        )
    try:
        visible_ids = assistant.reload_knowledge(auth)
    except (OSError, ValueError, ValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Knowledge base file is invalid and could not be reloaded. "
                "Existing documents were kept."
            ),
        ) from exc
    return {
        "status": "reloaded",
        "tenantId": auth.tenant_id,
        "documentIds": visible_ids,
        "documentCount": len(visible_ids),
    }
