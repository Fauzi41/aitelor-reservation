"""Pydantic v2 domain models, tool contracts, and API schemas."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr


class ConversationState(StrEnum):
    """Explicit lifecycle states for a reservation session."""

    INITIAL = "INITIAL"
    COLLECTING_INFORMATION = "COLLECTING_INFORMATION"
    CHECKING_AVAILABILITY = "CHECKING_AVAILABILITY"
    OFFERING_BOOKING = "OFFERING_BOOKING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    CREATING_BOOKING = "CREATING_BOOKING"
    BOOKING_CREATED = "BOOKING_CREATED"
    HANDOFF = "HANDOFF"
    FAILED = "FAILED"


class ActionStatus(StrEnum):
    """Structured status values returned to API and CLI callers."""

    ANSWERED = "answered"
    INSUFFICIENT_KNOWLEDGE = "insufficient_knowledge"
    COLLECTING_INFORMATION = "collecting_information"
    UNAVAILABLE = "unavailable"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    BOOKING_CREATED = "booking_created"
    HANDOFF_REQUIRED = "handoff_required"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class BookingFailureMode(StrEnum):
    """Deterministic failure modes injected for testing and evaluation."""

    NORMAL = "normal"
    UNKNOWN_CREATE_CONFIRMED_READBACK = "unknown_create_confirmed_readback"
    UNKNOWN_CREATE_UNKNOWN_READBACK = "unknown_create_unknown_readback"


class AuthContext(BaseModel):
    """Authenticated caller identity derived solely from the bearer token."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    tenant_id: str
    allowed_venues: tuple[str, ...]

    def can_access_venue(self, venue_id: str) -> bool:
        return venue_id in self.allowed_venues


class VenuePolicy(BaseModel):
    """Structured policy bounds enforced outside the model."""

    model_config = ConfigDict(populate_by_name=True, frozen=True)

    min_party_size: int | None = Field(default=None, alias="minPartySize")
    max_party_size: int | None = Field(default=None, alias="maxPartySize")
    dinner_open: str | None = Field(default=None, alias="dinnerOpen")
    dinner_close: str | None = Field(default=None, alias="dinnerClose")
    timezone: str = Field(default="Asia/Singapore")
    closed_weekdays: tuple[int, ...] = Field(default=(), alias="closedWeekdays")


class KnowledgeDocument(BaseModel):
    """Local venue knowledge document fixture."""

    model_config = ConfigDict(populate_by_name=True, frozen=True)

    id: str
    tenant_id: str = Field(alias="tenantId")
    venue_id: str = Field(alias="venueId")
    venue_name: str = Field(alias="venueName")
    effective_date: str = Field(alias="effectiveDate")
    content: str
    policy: VenuePolicy = Field(default_factory=VenuePolicy)


class RetrievalResult(BaseModel):
    """Tenant- and venue-scoped retrieval result."""

    documents: list[KnowledgeDocument] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list)


class ToolProposal(BaseModel):
    """Untrusted tool call proposed by a model adapter."""

    model_config = ConfigDict(extra="forbid")

    name: StrictStr
    arguments: dict[str, Any] = Field(default_factory=dict)


class FindAvailabilityArgs(BaseModel):
    """Validated argument schema for findAvailability."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    venue_id: StrictStr = Field(alias="venueId", min_length=1)
    date: StrictStr = Field(min_length=10, max_length=10)
    time: StrictStr = Field(min_length=5, max_length=5)
    party_size: StrictInt = Field(alias="partySize", ge=1)


class CreateBookingArgs(BaseModel):
    """Validated argument schema for createBooking."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    request_id: StrictStr = Field(alias="requestId", min_length=1)
    slot_id: StrictStr = Field(alias="slotId", min_length=1)
    guest_alias: StrictStr = Field(alias="guestAlias", min_length=1, max_length=40)
    party_size: StrictInt = Field(alias="partySize", ge=1)


class GetBookingByRequestArgs(BaseModel):
    """Validated argument schema for getBookingByRequest."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    request_id: StrictStr = Field(alias="requestId", min_length=1)


class HandoffArgs(BaseModel):
    """Validated argument schema for handoff."""

    model_config = ConfigDict(extra="forbid")

    reason: StrictStr = Field(min_length=1, max_length=100)
    summary: StrictStr = Field(min_length=1, max_length=500)


class AvailabilityResult(BaseModel):
    """Synthetic availability tool response."""

    model_config = ConfigDict(populate_by_name=True)

    status: Literal["available", "unavailable"]
    slot_id: str | None = Field(default=None, alias="slotId")


class BookingResult(BaseModel):
    """Synthetic booking create or readback response."""

    model_config = ConfigDict(populate_by_name=True)

    status: Literal["created", "unknown", "unavailable"]
    booking_id: str | None = Field(default=None, alias="bookingId")


class BookingRecord(BaseModel):
    """Stored booking record keyed by stable requestId."""

    model_config = ConfigDict(populate_by_name=True)

    booking_id: str = Field(alias="bookingId")
    request_id: str = Field(alias="requestId")
    tenant_id: str = Field(alias="tenantId")
    venue_id: str = Field(alias="venueId")
    venue_name: str = Field(alias="venueName")
    date: str
    time: str
    timezone: str = "Asia/Singapore"
    slot_id: str = Field(alias="slotId")
    guest_alias: str = Field(alias="guestAlias")
    party_size: int = Field(alias="partySize")
    created_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat(),
        alias="createdAt",
    )


class HandoffRecord(BaseModel):
    """Local staff handoff record created without external side effects."""

    model_config = ConfigDict(populate_by_name=True)

    handoff_id: str = Field(alias="handoffId")
    tenant_id: str = Field(alias="tenantId")
    session_ref: str = Field(alias="sessionRef")
    reason: str
    summary: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat(),
        alias="createdAt",
    )


class ReservationDraft(BaseModel):
    """Partially or fully collected booking parameters for a session."""

    model_config = ConfigDict(populate_by_name=True)

    venue_id: str | None = Field(default=None, alias="venueId")
    venue_name: str | None = Field(default=None, alias="venueName")
    date: str | None = None
    time: str | None = None
    party_size: int | None = Field(default=None, alias="partySize")
    guest_alias: str | None = Field(default=None, alias="guestAlias")

    def missing_fields(self) -> list[str]:
        missing: list[str] = []
        if not self.venue_id:
            missing.append("venue")
        if not self.date:
            missing.append("date")
        if not self.time:
            missing.append("time")
        if self.party_size is None:
            missing.append("party_size")
        if not self.guest_alias:
            missing.append("guest_alias")
        return missing


class PendingOffer(BaseModel):
    """Exact proposed booking offer awaiting explicit user confirmation."""

    model_config = ConfigDict(populate_by_name=True)

    offer_id: str = Field(alias="offerId")
    request_id: str = Field(alias="requestId")
    venue_id: str = Field(alias="venueId")
    venue_name: str = Field(alias="venueName")
    date: str
    time: str
    timezone: str = "Asia/Singapore"
    party_size: int = Field(alias="partySize")
    slot_id: str = Field(alias="slotId")
    guest_alias: str = Field(alias="guestAlias")

    def fingerprint(self) -> tuple[str, str, str, int, str]:
        return (self.venue_id, self.date, self.time, self.party_size, self.slot_id)


class TraceEvent(BaseModel):
    """Minimal safe trace entry containing metadata only, never secrets or raw text."""

    model_config = ConfigDict(populate_by_name=True)

    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    event: str
    tenant_id: str = Field(alias="tenantId")
    session_ref: str = Field(alias="sessionRef")
    state: ConversationState
    details: dict[str, str | int | bool | list[str]] = Field(default_factory=dict)


class SessionState(BaseModel):
    """Tenant- and account-isolated conversation session state."""

    model_config = ConfigDict(populate_by_name=True)

    session_key: str = Field(alias="sessionKey")
    session_id: str = Field(alias="sessionId")
    tenant_id: str = Field(alias="tenantId")
    account_id: str = Field(alias="accountId")
    state: ConversationState = ConversationState.INITIAL
    selected_venue_id: str | None = Field(default=None, alias="selectedVenueId")
    draft: ReservationDraft = Field(default_factory=ReservationDraft)
    pending_offer: PendingOffer | None = Field(default=None, alias="pendingOffer")
    confirmation_received: bool = Field(default=False, alias="confirmationReceived")
    confirmed_booking: BookingRecord | None = Field(default=None, alias="confirmedBooking")
    handoff_locked: bool = Field(default=False, alias="handoffLocked")
    handoff_reason: str | None = Field(default=None, alias="handoffReason")
    unknown_request_ids: list[str] = Field(default_factory=list, alias="unknownRequestIds")
    tracked_request_ids: list[str] = Field(default_factory=list, alias="trackedRequestIds")
    handoff_ids: list[str] = Field(default_factory=list, alias="handoffIds")
    offer_sequence: int = Field(default=0, alias="offerSequence")
    trace_events: list[TraceEvent] = Field(default_factory=list, alias="traceEvents")


class ChatRequest(BaseModel):
    """Incoming HTTP chat request payload."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    session_id: StrictStr = Field(alias="sessionId", min_length=1, max_length=128)
    message: StrictStr = Field(min_length=1, max_length=2000)
    venue_id: StrictStr | None = Field(default=None, alias="venueId", min_length=1, max_length=32)


class AssistantResponse(BaseModel):
    """Structured response shared by FastAPI, CLI, and evaluation runner."""

    model_config = ConfigDict(populate_by_name=True)

    answer: str
    source_document_ids: list[str] = Field(default_factory=list, alias="sourceDocumentIds")
    action_status: ActionStatus = Field(alias="actionStatus")
    handoff_reason: str | None = Field(default=None, alias="handoffReason")
    booking_id: str | None = Field(default=None, alias="bookingId")
    handoff_id: str | None = Field(default=None, alias="handoffId")
    state: ConversationState
    proposed_booking: PendingOffer | None = Field(default=None, alias="proposedBooking")


class SessionSummaryResponse(BaseModel):
    """Safe tenant-isolated session inspection payload."""

    model_config = ConfigDict(populate_by_name=True)

    session_id: str = Field(alias="sessionId")
    tenant_id: str = Field(alias="tenantId")
    state: ConversationState
    selected_venue_id: str | None = Field(default=None, alias="selectedVenueId")
    draft: ReservationDraft
    pending_offer: PendingOffer | None = Field(default=None, alias="pendingOffer")
    confirmed_booking: BookingRecord | None = Field(default=None, alias="confirmedBooking")
    handoff_ids: list[str] = Field(default_factory=list, alias="handoffIds")
    trace_events: list[TraceEvent] = Field(default_factory=list, alias="traceEvents")


class TenantStateResponse(BaseModel):
    """Tenant-scoped operational snapshot for the inspector Trace and Handoffs tabs."""

    model_config = ConfigDict(populate_by_name=True)

    tenant_id: str = Field(alias="tenantId")
    account_id: str = Field(alias="accountId")
    venues: list[str]
    tool_counts: dict[str, int] = Field(alias="toolCounts")
    rejections: int
    handoffs: list[HandoffRecord]
    trace: list[TraceEvent]
