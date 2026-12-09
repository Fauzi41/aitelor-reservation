"""Explicit conversation state machine for controlled reservation flows."""

from __future__ import annotations

from app.core.config import hash_session_ref
from app.core.schemas import (
    BookingRecord,
    ConversationState,
    PendingOffer,
    SessionState,
    TraceEvent,
)


class InvalidStateTransitionError(Exception):
    """Raised when code attempts an illegal conversation state transition."""


ALLOWED_TRANSITIONS: dict[ConversationState, frozenset[ConversationState]] = {
    ConversationState.INITIAL: frozenset(
        {
            ConversationState.INITIAL,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.CHECKING_AVAILABILITY,
            ConversationState.HANDOFF,
            ConversationState.FAILED,
        }
    ),
    ConversationState.COLLECTING_INFORMATION: frozenset(
        {
            ConversationState.INITIAL,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.CHECKING_AVAILABILITY,
            ConversationState.HANDOFF,
            ConversationState.FAILED,
        }
    ),
    ConversationState.CHECKING_AVAILABILITY: frozenset(
        {
            ConversationState.OFFERING_BOOKING,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.HANDOFF,
            ConversationState.FAILED,
        }
    ),
    ConversationState.OFFERING_BOOKING: frozenset(
        {
            ConversationState.AWAITING_CONFIRMATION,
            ConversationState.FAILED,
        }
    ),
    ConversationState.AWAITING_CONFIRMATION: frozenset(
        {
            ConversationState.INITIAL,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.CHECKING_AVAILABILITY,
            ConversationState.AWAITING_CONFIRMATION,
            ConversationState.CREATING_BOOKING,
            ConversationState.HANDOFF,
            ConversationState.FAILED,
        }
    ),
    ConversationState.CREATING_BOOKING: frozenset(
        {
            ConversationState.BOOKING_CREATED,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.HANDOFF,
            ConversationState.FAILED,
        }
    ),
    ConversationState.BOOKING_CREATED: frozenset(
        {
            ConversationState.INITIAL,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.CHECKING_AVAILABILITY,
            ConversationState.BOOKING_CREATED,
            ConversationState.HANDOFF,
        }
    ),
    ConversationState.HANDOFF: frozenset(
        {
            ConversationState.INITIAL,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.CHECKING_AVAILABILITY,
            ConversationState.HANDOFF,
        }
    ),
    ConversationState.FAILED: frozenset(
        {
            ConversationState.INITIAL,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.CHECKING_AVAILABILITY,
            ConversationState.HANDOFF,
        }
    ),
}


def append_trace(
    session: SessionState,
    event: str,
    details: dict[str, str | int | bool | list[str]] | None = None,
) -> TraceEvent:
    """Append a minimal, secret-free trace event using a hashed session reference."""
    entry = TraceEvent(
        event=event,
        tenant_id=session.tenant_id,
        session_ref=hash_session_ref(session.session_id),
        state=session.state,
        details=details or {},
    )
    session.trace_events.append(entry)
    return entry


class ReservationStateMachine:
    """Enforces explicit conversation transitions and offer confirmation binding."""

    def transition(self, session: SessionState, target: ConversationState) -> None:
        current = session.state
        if target not in ALLOWED_TRANSITIONS[current]:
            raise InvalidStateTransitionError(
                f"Illegal state transition from {current.value} to {target.value}."
            )
        if current != target:
            session.state = target
            append_trace(
                session,
                "state_transition",
                {"from": current.value, "to": target.value},
            )

    def invalidate_offer(self, session: SessionState, *, reason: str) -> None:
        """Clear any pending offer and confirmation binding."""
        had_offer = session.pending_offer is not None or session.confirmation_received
        session.pending_offer = None
        session.confirmation_received = False
        if had_offer:
            append_trace(session, "offer_invalidated", {"reason": reason})

    def present_offer(self, session: SessionState, offer: PendingOffer) -> None:
        """Record an exact slot offer and advance to AWAITING_CONFIRMATION."""
        self.transition(session, ConversationState.OFFERING_BOOKING)
        session.pending_offer = offer
        session.confirmation_received = False
        if offer.request_id not in session.tracked_request_ids:
            session.tracked_request_ids.append(offer.request_id)
        append_trace(
            session,
            "offer_presented",
            {
                "offer_id": offer.offer_id,
                "request_id": offer.request_id,
                "venue_id": offer.venue_id,
                "slot_id": offer.slot_id,
            },
        )
        self.transition(session, ConversationState.AWAITING_CONFIRMATION)

    def confirm_offer(self, session: SessionState) -> PendingOffer:
        """Bind explicit user confirmation to the active offer and enter CREATING_BOOKING."""
        if (
            session.state != ConversationState.AWAITING_CONFIRMATION
            or session.pending_offer is None
        ):
            raise InvalidStateTransitionError(
                "Cannot confirm booking without an active pending offer."
            )
        session.confirmation_received = True
        self.transition(session, ConversationState.CREATING_BOOKING)
        return session.pending_offer

    def complete_booking(self, session: SessionState, booking: BookingRecord) -> None:
        """Finalize booking creation and clear the pending offer."""
        self.transition(session, ConversationState.BOOKING_CREATED)
        session.confirmed_booking = booking
        session.pending_offer = None
        session.confirmation_received = False
        session.handoff_locked = False
        session.handoff_reason = None
        if booking.request_id not in session.tracked_request_ids:
            session.tracked_request_ids.append(booking.request_id)

    def enter_handoff(
        self,
        session: SessionState,
        handoff_id: str,
        reason: str,
        *,
        locked: bool = False,
    ) -> None:
        """Transition session to HANDOFF and clear any pending offer."""
        session.pending_offer = None
        session.confirmation_received = False
        session.handoff_locked = locked
        session.handoff_reason = reason
        if handoff_id not in session.handoff_ids:
            session.handoff_ids.append(handoff_id)
        self.transition(session, ConversationState.HANDOFF)
        append_trace(
            session,
            "handoff_recorded",
            {"handoff_id": handoff_id, "reason": reason, "locked": locked},
        )

    def enter_failed(self, session: SessionState, reason: str) -> None:
        """Transition session to FAILED and clear any pending offer."""
        session.pending_offer = None
        session.confirmation_received = False
        self.transition(session, ConversationState.FAILED)
        append_trace(session, "session_failed", {"reason": reason})
