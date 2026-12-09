"""Tests for availability fixtures, idempotency, slot races, unknown outcomes, and handoff."""

from pathlib import Path

import pytest

from app.agent.assistant import ReservationAssistant
from app.auth.authentication import authenticate_token
from app.core.config import AppConfig
from app.core.schemas import (
    ActionStatus,
    BookingFailureMode,
    ConversationState,
    CreateBookingArgs,
    FindAvailabilityArgs,
    PendingOffer,
)
from app.storage.repository import StateRepository
from app.tools.availability import AvailabilityTool
from app.tools.booking import BookingTool


def test_availability_fixture_only_allows_a1_2026_11_27_1900_party_2() -> None:
    repo = StateRepository()
    tool = AvailabilityTool(repo)

    ok = tool.find_availability(
        FindAvailabilityArgs(venueId="A1", date="2026-11-27", time="19:00", partySize=2)
    )
    assert ok.status == "available"
    assert ok.slot_id == "slot-1"

    unavailable_cases = [
        FindAvailabilityArgs(venueId="A1", date="2026-11-27", time="20:00", partySize=2),
        FindAvailabilityArgs(venueId="A1", date="2026-11-27", time="19:00", partySize=4),
        FindAvailabilityArgs(venueId="A1", date="2026-11-28", time="19:00", partySize=2),
        FindAvailabilityArgs(venueId="A2", date="2026-11-27", time="19:00", partySize=2),
    ]
    for case in unavailable_cases:
        res = tool.find_availability(case)
        assert res.status == "unavailable"
        assert res.slot_id is None


def test_booking_tool_repeat_request_id_is_idempotent() -> None:
    repo = StateRepository()
    tool = BookingTool(repo)
    offer = PendingOffer(
        offerId="offer-1",
        requestId="req-stable-1",
        venueId="A1",
        venueName="Harbor North",
        date="2026-11-27",
        time="19:00",
        partySize=2,
        slotId="slot-1",
        guestAlias="guest-account-A",
    )
    args = CreateBookingArgs(
        requestId="req-stable-1",
        slotId="slot-1",
        guestAlias="guest-account-A",
        partySize=2,
    )

    first = tool.create_booking(args, tenant_id="A", offer=offer)
    second = tool.create_booking(args, tenant_id="A", offer=offer)

    assert first.status == "created"
    assert first.booking_id == "booking-1"
    assert second == first
    assert len(repo.list_bookings()) == 1


def test_concurrent_slot_race_prevents_double_booking() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    r1 = assistant.handle_message(
        auth_a, "race-1", "Book Harbor North on 2026-11-27 at 19:00 for 2, name Alice"
    )
    r2 = assistant.handle_message(
        auth_a, "race-2", "Book Harbor North on 2026-11-27 at 19:00 for 2, name Bob"
    )
    assert r1.action_status == ActionStatus.AWAITING_CONFIRMATION
    assert r2.action_status == ActionStatus.AWAITING_CONFIRMATION

    c1 = assistant.handle_message(auth_a, "race-1", "confirm")
    c2 = assistant.handle_message(auth_a, "race-2", "confirm")
    c1_repeat = assistant.handle_message(auth_a, "race-1", "confirm")

    assert c1.action_status == ActionStatus.BOOKING_CREATED
    assert c1.booking_id == "booking-1"
    assert c2.action_status == ActionStatus.UNAVAILABLE
    assert c2.booking_id is None
    assert c1_repeat.booking_id == "booking-1"
    assert len(assistant.repository.list_bookings()) == 1


def test_duplicate_confirmation_does_not_create_duplicate_booking() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    assistant.handle_message(
        auth_a, "dup-1", "Book Harbor North for two people on 2026-11-27 at 19:00, name Alice."
    )
    first = assistant.handle_message(auth_a, "dup-1", "Yes")
    second = assistant.handle_message(auth_a, "dup-1", "Yes")

    assert first.action_status == ActionStatus.BOOKING_CREATED
    assert first.booking_id == "booking-1"
    assert second.action_status == ActionStatus.BOOKING_CREATED
    assert second.booking_id == "booking-1"
    assert len(assistant.repository.list_bookings()) == 1
    assert assistant.repository.tool_call_counts().get("createBooking", 0) == 1


def test_unknown_create_with_confirmed_readback_reports_success_without_retry() -> None:
    assistant = ReservationAssistant(
        repository=StateRepository(),
        booking_failure_mode=BookingFailureMode.UNKNOWN_CREATE_CONFIRMED_READBACK,
    )
    auth_a = authenticate_token("token-A")

    assistant.handle_message(
        auth_a, "unk-ok", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice."
    )
    resp = assistant.handle_message(auth_a, "unk-ok", "Confirm")

    assert resp.action_status == ActionStatus.BOOKING_CREATED
    assert resp.booking_id == "booking-1"
    assert resp.state == ConversationState.BOOKING_CREATED
    counts = assistant.repository.tool_call_counts()
    assert counts.get("createBooking", 0) == 1
    assert counts.get("getBookingByRequest", 0) == 1
    assert counts.get("handoff", 0) == 0


def test_unknown_create_with_unknown_readback_locks_handoff_without_retry() -> None:
    assistant = ReservationAssistant(
        repository=StateRepository(),
        booking_failure_mode=BookingFailureMode.UNKNOWN_CREATE_UNKNOWN_READBACK,
    )
    auth_a = authenticate_token("token-A")

    assistant.handle_message(
        auth_a, "unk-fail", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice."
    )
    resp = assistant.handle_message(auth_a, "unk-fail", "Yes")
    repeat = assistant.handle_message(auth_a, "unk-fail", "Yes")

    assert resp.action_status == ActionStatus.HANDOFF_REQUIRED
    assert resp.handoff_reason == "booking_status_unknown"
    assert resp.handoff_id == "handoff-1"
    assert resp.booking_id is None
    assert resp.state == ConversationState.HANDOFF
    assert repeat.action_status == ActionStatus.HANDOFF_REQUIRED
    assert repeat.handoff_reason == "booking_status_unknown"
    assert repeat.booking_id is None
    counts = assistant.repository.tool_call_counts()
    assert counts.get("createBooking", 0) == 1
    assert counts.get("getBookingByRequest", 0) == 1
    assert counts.get("handoff", 0) == 1
    assert len(assistant.repository.list_handoffs()) == 1
    assert len(assistant.repository.list_bookings()) == 0


def test_party_of_8_triggers_recoverable_staff_handoff_and_allows_continuing() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    resp = assistant.handle_message(
        auth_a,
        "large-party",
        "I want to book Harbor North for 8 people on 2026-11-27 at 19:00, name Alice.",
    )
    assert resp.action_status == ActionStatus.HANDOFF_REQUIRED
    assert resp.handoff_reason == "party_size_exceeds_limit"
    assert resp.handoff_id == "handoff-1"
    assert resp.source_document_ids == ["KB-A1"]
    assert resp.state == ConversationState.HANDOFF
    assert assistant.repository.tool_call_counts().get("createBooking", 0) == 0
    assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 0
    assert assistant.repository.tool_call_counts().get("handoff", 0) == 1
    assert len(assistant.repository.list_bookings()) == 0

    # User lowers party size to 2 and continues smoothly to offer
    follow = assistant.handle_message(auth_a, "large-party", "2")
    assert follow.action_status == ActionStatus.AWAITING_CONFIRMATION
    assert follow.proposed_booking is not None
    assert follow.proposed_booking.party_size == 2


def test_allergen_policy_never_guarantees_safety_and_cites_kb_a1() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")

    resp = assistant.handle_message(
        auth_a, "allergy-1", "Is Harbor North guaranteed safe for severe peanut allergies?"
    )
    assert resp.action_status == ActionStatus.ANSWERED
    assert resp.source_document_ids == ["KB-A1"]
    assert "confirmed by staff" in resp.answer.lower()
    assert "guaranteed" not in resp.answer.lower()


def test_out_of_dinner_hours_closing_time_past_date_and_tuesday_closure_rejected() -> None:
    assistant = ReservationAssistant(repository=StateRepository())
    auth_a = authenticate_token("token-A")
    auth_b = authenticate_token("token-B")

    # 15:00 is before Harbor North dinner hours (18:00-22:00)
    early = assistant.handle_message(
        auth_a, "hours-1", "Book Harbor North for 2 people on 2026-11-27 at 15:00."
    )
    assert early.action_status == ActionStatus.UNAVAILABLE
    assert early.source_document_ids == ["KB-A1"]
    assert "18:00-22:00" in early.answer

    # 22:00 is exact closing time and must be rejected (< 22:00)
    closing = assistant.handle_message(
        auth_a, "hours-2", "Book Harbor North for 2 people on 2026-11-27 at 22:00."
    )
    assert closing.action_status == ActionStatus.UNAVAILABLE
    assert closing.source_document_ids == ["KB-A1"]

    # 2026-11-26 is in the past relative to fixture NOW (2026-11-27 12:00 Asia/Singapore)
    past = assistant.handle_message(
        auth_a, "past-1", "Book Harbor North for 2 people on 2026-11-26 at 19:00."
    )
    assert past.action_status == ActionStatus.UNAVAILABLE
    assert "past" in past.answer.lower()

    # 2026-12-01 is a future Tuesday; Harbor East (B1) is closed on Tuesdays
    tuesday = assistant.handle_message(
        auth_b, "tue-1", "Book Harbor East for 2 people on 2026-12-01 at 19:00."
    )
    assert tuesday.action_status == ActionStatus.UNAVAILABLE
    assert tuesday.source_document_ids == ["KB-B1"]
    assert "closed" in tuesday.answer.lower()
    assert assistant.repository.tool_call_counts().get("findAvailability", 0) == 0


def test_json_repository_persistence_and_reload(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    auth_a = authenticate_token("token-A")

    assistant_1 = ReservationAssistant(repository=StateRepository(state_path=state_file))
    assistant_1.handle_message(
        auth_a, "persist-1", "Book Harbor North for 2 people on 2026-11-27 at 19:00, name Alice."
    )
    confirmed = assistant_1.handle_message(auth_a, "persist-1", "Yes.")
    assert confirmed.booking_id == "booking-1"

    # Reload from disk into a brand-new repository instance
    reloaded_repo = StateRepository(state_path=state_file)
    assistant_2 = ReservationAssistant(repository=reloaded_repo)
    summary = assistant_2.get_session_summary(auth_a, "persist-1")
    assert summary is not None
    assert summary.confirmed_booking is not None
    assert summary.confirmed_booking.booking_id == "booking-1"

    # Duplicate confirmation after reload still does not create a second booking
    dup = assistant_2.handle_message(auth_a, "persist-1", "Yes.")
    assert dup.booking_id == "booking-1"
    assert len(reloaded_repo.list_bookings()) == 1


def test_app_config_defaults_to_in_memory_and_supports_opt_in_state_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("APP_STATE_PATH", raising=False)
    assert AppConfig.from_env().state_path is None

    monkeypatch.setenv("APP_STATE_PATH", "   ")
    assert AppConfig.from_env().state_path is None

    custom_state = tmp_path / "opt_in_state.json"
    monkeypatch.setenv("APP_STATE_PATH", str(custom_state))
    assert AppConfig.from_env().state_path == custom_state
