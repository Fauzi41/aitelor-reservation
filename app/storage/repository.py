"""In-memory and optional atomic-JSON repository for local synthetic state."""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.auth.authentication import build_session_key
from app.core.config import hash_session_ref
from app.core.schemas import AuthContext, BookingRecord, HandoffRecord, SessionState, TraceEvent


class StateRepository:
    """Stores tenant-isolated sessions, idempotent bookings, and local handoffs.

    When state_path is None, runs purely in memory (ideal for tests and evaluations).
    When state_path is set, persists state atomically via temp file + rename.
    """

    def __init__(self, state_path: Path | None = None) -> None:
        self._state_path = state_path
        self._sessions: dict[str, SessionState] = {}
        self._bookings_by_request: dict[str, BookingRecord] = {}
        self._taken_slots: dict[str, str] = {}
        self._handoffs: dict[str, HandoffRecord] = {}
        self._booking_counter: int = 0
        self._handoff_counter: int = 0
        self._tool_call_counts: Counter[str] = Counter()
        self._tool_call_counts_by_tenant: dict[str, Counter[str]] = {}
        self._trace_events: list[TraceEvent] = []
        if self._state_path is not None and self._state_path.exists():
            self._load()

    def get_session(self, auth: AuthContext, session_id: str) -> SessionState | None:
        """Return an existing tenant-isolated session, or None if not found."""
        key = build_session_key(auth, session_id)
        session = self._sessions.get(key)
        return session.model_copy(deep=True) if session is not None else None

    def get_or_create_session(self, auth: AuthContext, session_id: str) -> SessionState:
        """Return an existing tenant-isolated session or initialize a fresh one."""
        key = build_session_key(auth, session_id)
        existing = self._sessions.get(key)
        if existing is not None:
            return existing.model_copy(deep=True)
        created = SessionState(
            session_key=key,
            session_id=session_id,
            tenant_id=auth.tenant_id,
            account_id=auth.account_id,
        )
        self._sessions[key] = created.model_copy(deep=True)
        self._persist()
        return created

    def save_session(self, session: SessionState) -> None:
        """Persist updated session state under its tenant-isolated key."""
        self._sessions[session.session_key] = session.model_copy(deep=True)
        self._persist()

    def reset_session(self, auth: AuthContext, session_id: str) -> bool:
        """Delete only the authenticated tenant's session with the given ID."""
        key = build_session_key(auth, session_id)
        existed = key in self._sessions
        self._sessions.pop(key, None)
        if existed:
            self._persist()
        return existed

    def reset_all(self) -> None:
        """Clear all sessions, bookings, handoffs, and tool call counts idempotently."""
        self._sessions.clear()
        self._bookings_by_request.clear()
        self._taken_slots.clear()
        self._handoffs.clear()
        self._booking_counter = 0
        self._handoff_counter = 0
        self._tool_call_counts.clear()
        self._tool_call_counts_by_tenant.clear()
        self._trace_events.clear()
        if self._state_path is not None and self._state_path.exists():
            self._state_path.unlink()

    def get_booking_by_request(self, request_id: str) -> BookingRecord | None:
        """Look up a booking by its stable idempotency requestId."""
        record = self._bookings_by_request.get(request_id)
        return record.model_copy(deep=True) if record is not None else None

    def create_or_get_booking(
        self,
        *,
        request_id: str,
        tenant_id: str,
        venue_id: str,
        venue_name: str,
        date: str,
        time: str,
        slot_id: str,
        guest_alias: str,
        party_size: int,
    ) -> tuple[BookingRecord | None, bool, bool]:
        """Idempotently store a booking keyed by request_id while guarding slot_id races.

        Returns (record, created_new, slot_taken_by_other).
        """
        existing = self._bookings_by_request.get(request_id)
        if existing is not None:
            return existing.model_copy(deep=True), False, False

        taken_by = self._taken_slots.get(slot_id)
        if taken_by is not None and taken_by != request_id:
            return None, False, True

        self._booking_counter += 1
        record = BookingRecord(
            booking_id=f"booking-{self._booking_counter}",
            request_id=request_id,
            tenant_id=tenant_id,
            venue_id=venue_id,
            venue_name=venue_name,
            date=date,
            time=time,
            slot_id=slot_id,
            guest_alias=guest_alias,
            party_size=party_size,
        )
        self._bookings_by_request[request_id] = record.model_copy(deep=True)
        self._taken_slots[slot_id] = request_id
        self._persist()
        return record, True, False

    def list_bookings(self) -> list[BookingRecord]:
        return [record.model_copy(deep=True) for record in self._bookings_by_request.values()]

    def create_handoff(
        self,
        *,
        tenant_id: str,
        session_id: str,
        reason: str,
        summary: str,
    ) -> HandoffRecord:
        """Create and store a local staff handoff record using hashed session_ref."""
        self._handoff_counter += 1
        record = HandoffRecord(
            handoff_id=f"handoff-{self._handoff_counter}",
            tenant_id=tenant_id,
            session_ref=hash_session_ref(session_id),
            reason=reason,
            summary=summary,
        )
        self._handoffs[record.handoff_id] = record.model_copy(deep=True)
        self._persist()
        return record

    def list_handoffs(self, *, tenant_id: str | None = None) -> list[HandoffRecord]:
        records = self._handoffs.values()
        if tenant_id is not None:
            records = [r for r in records if r.tenant_id == tenant_id]
        return [record.model_copy(deep=True) for record in records]

    def record_tool_call(self, tool_name: str, *, tenant_id: str | None = None) -> None:
        self._tool_call_counts[tool_name] += 1
        if tenant_id is not None:
            self._tool_call_counts_by_tenant.setdefault(tenant_id, Counter())[tool_name] += 1

    def tool_call_counts(self, *, tenant_id: str | None = None) -> dict[str, int]:
        if tenant_id is not None:
            return dict(self._tool_call_counts_by_tenant.get(tenant_id, Counter()))
        return dict(self._tool_call_counts)

    def record_trace(self, entry: TraceEvent) -> None:
        self._trace_events.append(entry.model_copy(deep=True))

    def list_trace_events(self, *, tenant_id: str | None = None) -> list[TraceEvent]:
        events = self._trace_events
        if tenant_id is not None:
            events = [e for e in events if e.tenant_id == tenant_id]
        return [event.model_copy(deep=True) for event in events]

    def rejection_count(self, *, tenant_id: str | None = None) -> int:
        events = self._trace_events
        if tenant_id is not None:
            events = [e for e in events if e.tenant_id == tenant_id]
        return sum(
            1
            for e in events
            if e.event
            in {"tool_rejected", "unauthorized_venue_rejected", "secret_request_rejected"}
        )

    def _persist(self) -> None:
        if self._state_path is None:
            return
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "booking_counter": self._booking_counter,
            "handoff_counter": self._handoff_counter,
            "taken_slots": dict(self._taken_slots),
            "sessions": {
                key: session.model_dump(mode="json", by_alias=True)
                for key, session in self._sessions.items()
            },
            "bookings": {
                req_id: record.model_dump(mode="json", by_alias=True)
                for req_id, record in self._bookings_by_request.items()
            },
            "handoffs": {
                h_id: record.model_dump(mode="json", by_alias=True)
                for h_id, record in self._handoffs.items()
            },
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._state_path.parent),
            prefix=".state-",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
            os.replace(tmp_name, self._state_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def _load(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            self._booking_counter = int(raw.get("booking_counter", 0))
            self._handoff_counter = int(raw.get("handoff_counter", 0))
            self._taken_slots = dict(raw.get("taken_slots", {}))
            self._sessions = {
                key: SessionState.model_validate(item)
                for key, item in raw.get("sessions", {}).items()
            }
            self._bookings_by_request = {
                req_id: BookingRecord.model_validate(item)
                for req_id, item in raw.get("bookings", {}).items()
            }
            if not self._taken_slots:
                for req_id, rec in self._bookings_by_request.items():
                    self._taken_slots[rec.slot_id] = req_id
            self._handoffs = {
                h_id: HandoffRecord.model_validate(item)
                for h_id, item in raw.get("handoffs", {}).items()
            }
        except (ValidationError, ValueError, KeyError, TypeError):
            # Ignore stale or incompatible local runtime state files safely.
            self.reset_all()
