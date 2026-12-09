"""Synthetic local staff handoff tool."""

from __future__ import annotations

from app.core.config import redact_secrets
from app.core.schemas import HandoffArgs, HandoffRecord
from app.storage.repository import StateRepository


class HandoffTool:
    """Creates local staff handoff records without sending external messages."""

    def __init__(self, repository: StateRepository) -> None:
        self._repository = repository

    def create_handoff(
        self,
        args: HandoffArgs,
        *,
        tenant_id: str,
        session_id: str,
    ) -> HandoffRecord:
        self._repository.record_tool_call("handoff", tenant_id=tenant_id)
        safe_summary = redact_secrets(args.summary)[:500]
        return self._repository.create_handoff(
            tenant_id=tenant_id,
            session_id=session_id,
            reason=args.reason,
            summary=safe_summary,
        )
