"""Synthetic idempotent booking tool with injectable unknown outcomes and slot-race guard."""

from __future__ import annotations

from app.core.schemas import (
    BookingFailureMode,
    BookingResult,
    CreateBookingArgs,
    GetBookingByRequestArgs,
    PendingOffer,
)
from app.storage.repository import StateRepository


class BookingTool:
    """Executes synthetic createBooking and getBookingByRequest operations."""

    def __init__(
        self,
        repository: StateRepository,
        failure_mode: BookingFailureMode = BookingFailureMode.NORMAL,
    ) -> None:
        self._repository = repository
        self.failure_mode = failure_mode

    def create_booking(
        self,
        args: CreateBookingArgs,
        *,
        tenant_id: str,
        offer: PendingOffer,
        failure_mode_override: BookingFailureMode | None = None,
    ) -> BookingResult:
        self._repository.record_tool_call("createBooking", tenant_id=tenant_id)
        active_mode = (
            failure_mode_override if failure_mode_override is not None else self.failure_mode
        )

        existing = self._repository.get_booking_by_request(args.request_id)
        if existing is not None:
            return BookingResult(status="created", booking_id=existing.booking_id)

        if active_mode == BookingFailureMode.UNKNOWN_CREATE_UNKNOWN_READBACK:
            return BookingResult(status="unknown")

        record, _, slot_taken = self._repository.create_or_get_booking(
            request_id=args.request_id,
            tenant_id=tenant_id,
            venue_id=offer.venue_id,
            venue_name=offer.venue_name,
            date=offer.date,
            time=offer.time,
            slot_id=args.slot_id,
            guest_alias=args.guest_alias,
            party_size=args.party_size,
        )

        if slot_taken or record is None:
            return BookingResult(status="unavailable")

        if active_mode == BookingFailureMode.UNKNOWN_CREATE_CONFIRMED_READBACK:
            return BookingResult(status="unknown")

        return BookingResult(status="created", booking_id=record.booking_id)

    def get_booking_by_request(
        self,
        args: GetBookingByRequestArgs,
        *,
        tenant_id: str | None = None,
    ) -> BookingResult:
        self._repository.record_tool_call("getBookingByRequest", tenant_id=tenant_id)
        record = self._repository.get_booking_by_request(args.request_id)
        if record is not None:
            return BookingResult(status="created", booking_id=record.booking_id)
        return BookingResult(status="unknown")
