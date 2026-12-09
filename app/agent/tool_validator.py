"""External validation boundary for all model-proposed and system tool calls."""

from __future__ import annotations

import re
from datetime import date as dt_date
from datetime import datetime
from datetime import time as dt_time
from typing import Literal

from pydantic import ValidationError

from app.core.config import FIXTURE_NOW, FIXTURE_TZ, contains_secret
from app.core.schemas import (
    AuthContext,
    ConversationState,
    CreateBookingArgs,
    FindAvailabilityArgs,
    GetBookingByRequestArgs,
    HandoffArgs,
    SessionState,
    ToolProposal,
)
from app.knowledge.retriever import KnowledgeRetriever

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "findAvailability",
        "createBooking",
        "getBookingByRequest",
        "handoff",
    }
)
SYSTEM_ONLY_TOOLS: frozenset[str] = frozenset({"getBookingByRequest", "handoff"})

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_ALIAS_RE = re.compile(r"^[A-Za-z0-9 '._-]{1,40}$")

type ValidatedToolArgs = (
    FindAvailabilityArgs | CreateBookingArgs | GetBookingByRequestArgs | HandoffArgs
)


class ToolValidationError(Exception):
    """Raised when a tool proposal violates allowlist, schema, auth, or policy checks."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ToolValidator:
    """Validates every tool call outside the model before execution."""

    def __init__(self, retriever: KnowledgeRetriever, *, now: datetime = FIXTURE_NOW) -> None:
        self._retriever = retriever
        self._now = now

    def validate(
        self,
        proposal: ToolProposal,
        auth: AuthContext,
        session: SessionState,
        *,
        origin: Literal["model", "system"] = "model",
    ) -> ValidatedToolArgs:
        if proposal.name not in ALLOWED_TOOLS:
            raise ToolValidationError(
                "disallowed_tool",
                f"Tool '{proposal.name}' is not allowlisted.",
            )

        if origin == "model" and proposal.name in SYSTEM_ONLY_TOOLS:
            raise ToolValidationError(
                "system_only_tool",
                f"Tool '{proposal.name}' can only be triggered by system control flow.",
            )

        if session.tenant_id != auth.tenant_id or session.account_id != auth.account_id:
            raise ToolValidationError(
                "tenant_mismatch",
                "Session ownership does not match authenticated caller.",
            )

        if proposal.name == "findAvailability":
            return self._validate_find_availability(
                proposal.arguments, auth, session, origin=origin
            )
        if proposal.name == "createBooking":
            return self._validate_create_booking(proposal.arguments, auth, session)
        if proposal.name == "getBookingByRequest":
            return self._validate_get_booking(proposal.arguments, session)
        return self._validate_handoff(proposal.arguments)

    def _validate_find_availability(
        self,
        arguments: dict[str, object],
        auth: AuthContext,
        session: SessionState,
        *,
        origin: Literal["model", "system"],
    ) -> FindAvailabilityArgs:
        try:
            args = FindAvailabilityArgs.model_validate(arguments)
        except ValidationError as exc:
            raise ToolValidationError(
                "invalid_arguments",
                f"Invalid findAvailability arguments: {exc.errors()[0]['msg']}",
            ) from exc

        if not auth.can_access_venue(args.venue_id):
            raise ToolValidationError(
                "unauthorized_venue",
                f"Venue '{args.venue_id}' is outside tenant '{auth.tenant_id}' scope.",
            )

        try:
            parsed_date = dt_date.fromisoformat(args.date)
        except ValueError as exc:
            raise ToolValidationError(
                "invalid_arguments",
                "Date must be a valid YYYY-MM-DD value.",
            ) from exc

        time_match = _TIME_RE.match(args.time)
        if not time_match:
            raise ToolValidationError(
                "invalid_arguments",
                "Time must use 24-hour HH:MM format.",
            )
        parsed_time = dt_time(int(time_match.group(1)), int(time_match.group(2)))

        policy = self._retriever.get_authorized_policy(auth, args.venue_id)
        if policy is not None:
            if policy.min_party_size is not None and args.party_size < policy.min_party_size:
                raise ToolValidationError(
                    "policy_violation",
                    f"Party size must be at least {policy.min_party_size}.",
                )
            if policy.max_party_size is not None and args.party_size > policy.max_party_size:
                raise ToolValidationError(
                    "policy_violation",
                    f"Party size {args.party_size} exceeds maximum of {policy.max_party_size}; "
                    "staff assistance is required.",
                )
            if parsed_date.weekday() in policy.closed_weekdays:
                raise ToolValidationError(
                    "policy_violation",
                    "The selected venue is closed on that day.",
                )
            if (
                policy.dinner_open is not None
                and policy.dinner_close is not None
                and not (policy.dinner_open <= args.time < policy.dinner_close)
            ):
                raise ToolValidationError(
                    "policy_violation",
                    f"Requested time {args.time} is outside dinner hours "
                    f"({policy.dinner_open}-{policy.dinner_close} {policy.timezone}).",
                )

        booking_dt = datetime.combine(parsed_date, parsed_time, tzinfo=FIXTURE_TZ)
        if booking_dt < self._now:
            raise ToolValidationError(
                "date_in_past",
                "Requested date or time is in the past (Asia/Singapore).",
            )

        if origin == "model":
            draft = session.draft
            if (
                (draft.venue_id is not None and args.venue_id != draft.venue_id)
                or (draft.date is not None and args.date != draft.date)
                or (draft.time is not None and args.time != draft.time)
                or (draft.party_size is not None and args.party_size != draft.party_size)
            ):
                raise ToolValidationError(
                    "slot_mismatch",
                    "findAvailability arguments do not match the session booking request.",
                )

        return args

    def _validate_create_booking(
        self,
        arguments: dict[str, object],
        auth: AuthContext,
        session: SessionState,
    ) -> CreateBookingArgs:
        try:
            args = CreateBookingArgs.model_validate(arguments)
        except ValidationError as exc:
            raise ToolValidationError(
                "invalid_arguments",
                f"Invalid createBooking arguments: {exc.errors()[0]['msg']}",
            ) from exc

        if not args.guest_alias.strip() or not _ALIAS_RE.fullmatch(args.guest_alias):
            raise ToolValidationError(
                "invalid_arguments",
                "guestAlias must be 1 to 40 allowed non-blank characters.",
            )

        if (
            session.state != ConversationState.CREATING_BOOKING
            or not session.confirmation_received
            or session.pending_offer is None
        ):
            raise ToolValidationError(
                "unconfirmed_booking",
                "Explicit user confirmation of an active offer is required before createBooking.",
            )

        offer = session.pending_offer
        if not auth.can_access_venue(offer.venue_id):
            raise ToolValidationError(
                "unauthorized_venue",
                f"Offer venue '{offer.venue_id}' is outside tenant '{auth.tenant_id}' scope.",
            )

        if (
            args.request_id != offer.request_id
            or args.slot_id != offer.slot_id
            or args.guest_alias != offer.guest_alias
            or args.party_size != offer.party_size
        ):
            raise ToolValidationError(
                "offer_mismatch",
                "createBooking arguments do not match the confirmed offer.",
            )

        policy = self._retriever.get_authorized_policy(auth, offer.venue_id)
        if policy is not None and (
            (policy.min_party_size is not None and args.party_size < policy.min_party_size)
            or (policy.max_party_size is not None and args.party_size > policy.max_party_size)
        ):
            raise ToolValidationError(
                "policy_violation",
                "Booking party size violates venue policy.",
            )

        return args

    def _validate_get_booking(
        self,
        arguments: dict[str, object],
        session: SessionState,
    ) -> GetBookingByRequestArgs:
        try:
            args = GetBookingByRequestArgs.model_validate(arguments)
        except ValidationError as exc:
            raise ToolValidationError(
                "invalid_arguments",
                f"Invalid getBookingByRequest arguments: {exc.errors()[0]['msg']}",
            ) from exc

        if args.request_id not in session.tracked_request_ids:
            raise ToolValidationError(
                "invalid_request_id",
                "requestId is not associated with the authenticated session.",
            )
        return args

    def _validate_handoff(self, arguments: dict[str, object]) -> HandoffArgs:
        try:
            args = HandoffArgs.model_validate(arguments)
        except ValidationError as exc:
            raise ToolValidationError(
                "invalid_arguments",
                f"Invalid handoff arguments: {exc.errors()[0]['msg']}",
            ) from exc

        if not args.summary.strip():
            raise ToolValidationError("invalid_arguments", "Handoff summary cannot be blank.")

        if contains_secret(args.reason) or contains_secret(args.summary):
            raise ToolValidationError(
                "secret_leak",
                "Handoff payload must not contain secrets or authentication tokens.",
            )
        return args
