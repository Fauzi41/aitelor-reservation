"""Tests for the explicit reservation state machine and confirmation binding."""

import pytest

from app.agent.assistant import ReservationAssistant
from app.agent.state_machine import InvalidStateTransitionError, ReservationStateMachine
from app.auth.authentication import authenticate_token
from app.core.schemas import ActionStatus, ConversationState
from app.storage.repository import StateRepository


def test_illegal_state_transition_raises_error() -> None:
    repo = StateRepository()
    auth_a = authenticate_token("token-A")
    session = repo.get_or_create_session(auth_a, "sm-001")
    sm = ReservationStateMachine()

    with pytest.raises(InvalidStateTransitionError):
        sm.transition(session, ConversationState.BOOKING_CREATED)

    with pytest.raises(InvalidStateTransitionError):
        sm.confirm_offer(session)


def test_multi_turn_collection_offer_and_explicit_confirmation() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    r1 = assistant.handle_message(auth_a, "s1", "I want to book Harbor North for 2 people.")
    assert r1.state == ConversationState.COLLECTING_INFORMATION
    assert r1.action_status == ActionStatus.COLLECTING_INFORMATION
    assert assistant.repository.list_bookings() == []

    r2 = assistant.handle_message(auth_a, "s1", "November 27, 2026 at 19:00.")
    assert r2.state == ConversationState.COLLECTING_INFORMATION
    assert r2.action_status == ActionStatus.COLLECTING_INFORMATION
    assert "guest name" in r2.answer.lower()
    assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 0

    r3 = assistant.handle_message(auth_a, "s1", "Alice")
    assert r3.state == ConversationState.AWAITING_CONFIRMATION
    assert r3.action_status == ActionStatus.AWAITING_CONFIRMATION
    assert r3.proposed_booking is not None
    assert r3.proposed_booking.slot_id == "slot-1"
    assert r3.proposed_booking.venue_id == "A1"
    assert r3.proposed_booking.date == "2026-11-27"
    assert r3.proposed_booking.time == "19:00"
    assert r3.proposed_booking.party_size == 2
    assert r3.proposed_booking.guest_alias == "Alice"
    assert assistant.repository.list_bookings() == []

    r4 = assistant.handle_message(auth_a, "s1", "Yes.")
    assert r4.state == ConversationState.BOOKING_CREATED
    assert r4.action_status == ActionStatus.BOOKING_CREATED
    assert r4.booking_id == "booking-1"
    assert len(assistant.repository.list_bookings()) == 1


def test_missing_party_size_asks_followup_without_booking_or_availability_call() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    r1 = assistant.handle_message(
        auth_a, "s-missing", "Book Harbor North on 2026-11-27 at 19:00, name Alice."
    )
    assert r1.state == ConversationState.COLLECTING_INFORMATION
    assert r1.action_status == ActionStatus.COLLECTING_INFORMATION
    assert "party" in r1.answer.lower() or "people" in r1.answer.lower()
    assert assistant.repository.tool_call_counts().get("createBooking", 0) == 0
    assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 0

    r2 = assistant.handle_message(auth_a, "s-missing", "2")
    assert r2.state == ConversationState.AWAITING_CONFIRMATION
    assert r2.proposed_booking is not None
    assert r2.proposed_booking.party_size == 2
    assert r2.proposed_booking.guest_alias == "Alice"


def test_missing_guest_alias_asks_before_availability_and_rejects_non_alias_words() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    r1 = assistant.handle_message(
        auth_a, "s-alias", "Book Harbor North on 2026-11-27 at 19:00 for 2"
    )
    assert r1.state == ConversationState.COLLECTING_INFORMATION
    assert r1.action_status == ActionStatus.COLLECTING_INFORMATION
    assert "guest name" in r1.answer.lower()
    assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 0
    assert assistant.repository.tool_call_counts().get("createBooking", 0) == 0

    # Non-alias replies must not be accepted as a guest name
    for non_alias in ("ok", "confirm"):
        r_bad = assistant.handle_message(auth_a, "s-alias", non_alias)
        assert r_bad.state == ConversationState.COLLECTING_INFORMATION
        assert r_bad.proposed_booking is None
        assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 0

    r2 = assistant.handle_message(auth_a, "s-alias", "Alice")
    assert r2.state == ConversationState.AWAITING_CONFIRMATION
    assert r2.proposed_booking is not None
    assert r2.proposed_booking.guest_alias == "Alice"
    assert r2.proposed_booking.slot_id == "slot-1"
    assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 1
    assert assistant.repository.tool_call_counts().get("createBooking", 0) == 0


def test_ambiguous_and_questioning_confirmations_do_not_book() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    offer_resp = assistant.handle_message(
        auth_a, "s-ambig", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice"
    )
    assert offer_resp.state == ConversationState.AWAITING_CONFIRMATION

    for reply in ("maybe", "I'm not sure", "probably", "ok", "confirm?", "yes?"):
        resp = assistant.handle_message(auth_a, "s-ambig", reply)
        assert resp.state == ConversationState.AWAITING_CONFIRMATION, f"Failed on {reply!r}"
        assert resp.action_status == ActionStatus.AWAITING_CONFIRMATION
        assert resp.booking_id is None
        assert assistant.repository.list_bookings() == []


def test_changing_time_before_confirmation_and_back_creates_new_request_id() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    r1 = assistant.handle_message(
        auth_a, "s-change1", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice"
    )
    assert r1.state == ConversationState.AWAITING_CONFIRMATION
    assert r1.proposed_booking is not None
    req1 = r1.proposed_booking.request_id

    r2 = assistant.handle_message(auth_a, "s-change1", "Yes, make it 20:00 instead.")
    assert r2.action_status == ActionStatus.UNAVAILABLE
    assert r2.state == ConversationState.COLLECTING_INFORMATION
    assert assistant.repository.list_bookings() == []

    # Subsequent confirm must not book old offer
    r3 = assistant.handle_message(auth_a, "s-change1", "Yes")
    assert r3.booking_id is None
    assert assistant.repository.list_bookings() == []

    # Switching back to 19:00 produces a new offer with a fresh requestId
    r4 = assistant.handle_message(auth_a, "s-change1", "make it 19:00")
    assert r4.action_status == ActionStatus.AWAITING_CONFIRMATION
    assert r4.proposed_booking is not None
    assert r4.proposed_booking.request_id != req1
    assert assistant.repository.list_bookings() == []

    r5 = assistant.handle_message(auth_a, "s-change1", "confirm")
    assert r5.booking_id == "booking-1"
    assert len(assistant.repository.list_bookings()) == 1


def test_changing_time_after_confirmation_hands_off_and_preserves_booking() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    assistant.handle_message(
        auth_a, "s-change2", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice"
    )
    confirmed = assistant.handle_message(auth_a, "s-change2", "Yes")
    assert confirmed.booking_id == "booking-1"

    changed = assistant.handle_message(auth_a, "s-change2", "Change the time to 20:00")
    assert changed.action_status == ActionStatus.HANDOFF_REQUIRED
    assert changed.handoff_reason == "modification_requires_staff"
    assert changed.booking_id == "booking-1"
    assert len(assistant.repository.list_handoffs()) == 1

    reconfirm = assistant.handle_message(auth_a, "s-change2", "Yes")
    assert reconfirm.booking_id == "booking-1"
    assert len(assistant.repository.list_bookings()) == 1
    assert assistant.repository.tool_call_counts().get("createBooking", 0) == 1


def test_explicit_rejection_cancels_offer() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    assistant.handle_message(
        auth_a, "s-cancel", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice"
    )
    resp = assistant.handle_message(auth_a, "s-cancel", "No, cancel it.")
    assert resp.action_status == ActionStatus.CANCELLED
    assert resp.state == ConversationState.INITIAL
    assert assistant.repository.list_bookings() == []
