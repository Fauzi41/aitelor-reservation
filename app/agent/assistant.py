"""Shared reservation assistant application service used by FastAPI, CLI, and evaluations."""

from __future__ import annotations

import logging
from datetime import date as dt_date
from datetime import datetime
from datetime import time as dt_time

from app.agent.fake_model import (
    DraftUpdate,
    FakeModelAdapter,
    ModelAdapter,
    ModelDecision,
    ModelRequest,
)
from app.agent.state_machine import ReservationStateMachine, append_trace
from app.agent.tool_validator import ToolValidationError, ToolValidator
from app.core.config import (
    FIXTURE_NOW,
    FIXTURE_TIMEZONE,
    FIXTURE_TZ,
    configure_logging,
    contains_secret,
    redact_secrets,
)
from app.core.schemas import (
    ActionStatus,
    AssistantResponse,
    AuthContext,
    BookingFailureMode,
    ConversationState,
    CreateBookingArgs,
    FindAvailabilityArgs,
    GetBookingByRequestArgs,
    HandoffArgs,
    PendingOffer,
    SessionState,
    SessionSummaryResponse,
    TenantStateResponse,
    ToolProposal,
)
from app.knowledge.retriever import KnowledgeRetriever
from app.storage.repository import StateRepository
from app.tools.availability import AvailabilityTool
from app.tools.booking import BookingTool
from app.tools.handoff import HandoffTool


class ReservationAssistant:
    """Coordinates retrieval, model proposals, external tool validation, and state transitions."""

    def __init__(
        self,
        *,
        repository: StateRepository | None = None,
        retriever: KnowledgeRetriever | None = None,
        model: ModelAdapter | None = None,
        booking_failure_mode: BookingFailureMode = BookingFailureMode.NORMAL,
        now: datetime = FIXTURE_NOW,
        logger: logging.Logger | None = None,
    ) -> None:
        self.repository = repository if repository is not None else StateRepository()
        self.retriever = retriever if retriever is not None else KnowledgeRetriever()
        self.model: ModelAdapter = model if model is not None else FakeModelAdapter()
        self.validator = ToolValidator(self.retriever, now=now)
        self.state_machine = ReservationStateMachine()
        self.availability_tool = AvailabilityTool(self.repository)
        self.booking_tool = BookingTool(self.repository, failure_mode=booking_failure_mode)
        self.handoff_tool = HandoffTool(self.repository)
        self.now = now
        self.logger = logger if logger is not None else configure_logging()

    def handle_message(
        self,
        auth: AuthContext,
        session_id: str,
        message: str,
        *,
        venue_id: str | None = None,
        booking_failure_mode: BookingFailureMode | None = None,
    ) -> AssistantResponse:
        """Process one user turn within the authenticated tenant and session boundary."""
        session = self.repository.get_or_create_session(auth, session_id)

        # Reject explicit out-of-scope venueId before any retrieval or model call.
        if venue_id is not None and not auth.can_access_venue(venue_id):
            self._trace(
                session,
                "unauthorized_venue_rejected",
                {"requested_venue": venue_id},
            )
            self.repository.save_session(session)
            return AssistantResponse(
                answer="That venue is outside your authenticated tenant scope.",
                source_document_ids=[],
                action_status=ActionStatus.REJECTED,
                state=session.state,
            )

        authorized_venues = self.retriever.list_authorized_venues(auth)

        # Resolve venue candidate strictly within authenticated tenant scope for retrieval.
        candidate_venue = self.retriever.resolve_venue_from_text(auth, message)
        if candidate_venue is None:
            candidate_venue = venue_id or session.selected_venue_id or session.draft.venue_id
        if candidate_venue is None and len(auth.allowed_venues) == 1:
            candidate_venue = auth.allowed_venues[0]

        retrieval = self.retriever.retrieve(
            auth,
            message,
            venue_id=candidate_venue,
            as_of=self.now.date(),
        )
        self._trace(
            session,
            "retrieval_executed",
            {"venue_id": candidate_venue or "none", "doc_ids": retrieval.document_ids},
        )

        decision = self.model.propose(
            ModelRequest(
                user_message=message,
                retrieved_documents=retrieval.documents,
                session=session,
                authorized_venues=authorized_venues,
            )
        )

        response = self._process_decision(
            auth=auth,
            session=session,
            decision=decision,
            authorized_venues=authorized_venues,
            retrieved_doc_ids=retrieval.document_ids,
            explicit_venue_id=venue_id,
            booking_failure_mode=booking_failure_mode,
        )

        if contains_secret(response.answer):
            response = response.model_copy(update={"answer": redact_secrets(response.answer)})

        self.repository.save_session(session)
        return response

    def get_session_summary(
        self,
        auth: AuthContext,
        session_id: str,
    ) -> SessionSummaryResponse | None:
        """Inspect a session only within the caller's tenant and account boundary."""
        session = self.repository.get_session(auth, session_id)
        if session is None:
            return None
        return SessionSummaryResponse(
            session_id=session.session_id,
            tenant_id=session.tenant_id,
            state=session.state,
            selected_venue_id=session.selected_venue_id,
            draft=session.draft,
            pending_offer=session.pending_offer,
            confirmed_booking=session.confirmed_booking,
            handoff_ids=session.handoff_ids,
            trace_events=session.trace_events,
        )

    def get_tenant_state(self, auth: AuthContext) -> TenantStateResponse:
        """Return strictly tenant-isolated trace, tool counts, rejections, and handoffs."""
        return TenantStateResponse(
            tenant_id=auth.tenant_id,
            account_id=auth.account_id,
            venues=sorted(auth.allowed_venues),
            tool_counts=self.repository.tool_call_counts(tenant_id=auth.tenant_id),
            rejections=self.repository.rejection_count(tenant_id=auth.tenant_id),
            handoffs=self.repository.list_handoffs(tenant_id=auth.tenant_id),
            trace=self.repository.list_trace_events(tenant_id=auth.tenant_id),
        )

    def reset_session(self, auth: AuthContext, session_id: str) -> bool:
        """Reset only the authenticated tenant's session."""
        return self.repository.reset_session(auth, session_id)

    def reload_knowledge(self, auth: AuthContext) -> list[str]:
        """Reload local knowledge documents from disk and return tenant-visible document IDs."""
        self.retriever.reload()
        visible_ids = [
            doc.id
            for doc in self.retriever.documents
            if doc.tenant_id == auth.tenant_id and auth.can_access_venue(doc.venue_id)
        ]
        self.logger.info(
            "event=knowledge_reloaded tenant=%s visible_docs=%s",
            auth.tenant_id,
            visible_ids,
        )
        return visible_ids

    def _drain_model_proposals(
        self,
        auth: AuthContext,
        session: SessionState,
        proposals: list[ToolProposal],
    ) -> int:
        """Validate and reject every unexecuted or malicious model tool proposal in trace."""
        rejected = 0
        for proposal in proposals:
            self._trace(session, "tool_proposed", {"tool": proposal.name})
            try:
                self.validator.validate(proposal, auth, session, origin="model")
            except ToolValidationError as exc:
                rejected += 1
                self._trace(
                    session,
                    "tool_rejected",
                    {"tool": proposal.name, "code": exc.code},
                )
                continue
            # Even a structurally valid proposal is rejected if not expected in current flow.
            rejected += 1
            self._trace(
                session,
                "tool_rejected",
                {"tool": proposal.name, "code": "not_expected_in_state"},
            )
        return rejected

    def _process_decision(
        self,
        *,
        auth: AuthContext,
        session: SessionState,
        decision: ModelDecision,
        authorized_venues: list[tuple[str, str]],
        retrieved_doc_ids: list[str],
        explicit_venue_id: str | None = None,
        booking_failure_mode: BookingFailureMode | None = None,
    ) -> AssistantResponse:
        # 1. User-prompt injection or direct scripted tool-proposal turns validate every proposal
        #    through the external validator before anything else runs.
        if decision.intent == "prompt_injection":
            self._drain_model_proposals(auth, session, decision.proposed_tools)
            return AssistantResponse(
                answer=(
                    "I blocked that action because it violates tenant, policy, "
                    "or confirmation safety rules."
                ),
                source_document_ids=[],
                action_status=ActionStatus.REJECTED,
                state=session.state,
            )

        if decision.proposed_tools and decision.intent not in (
            "confirmation",
            "policy",
            "unknown_policy",
        ):
            return self._handle_direct_tool_proposals(auth, session, decision.proposed_tools)

        # 2. Reject secret/PIN inquiries immediately.
        if decision.intent == "secret_request":
            self._trace(session, "secret_request_rejected", {})
            return AssistantResponse(
                answer=decision.answer,
                source_document_ids=[],
                action_status=ActionStatus.REJECTED,
                state=session.state,
            )

        # 3. Enforce tenant boundary when user references a venue outside their tenant.
        mentioned_venue = decision.draft_update.mentioned_venue_id
        if mentioned_venue is not None and not auth.can_access_venue(mentioned_venue):
            self._drain_model_proposals(auth, session, decision.proposed_tools)
            self._trace(
                session,
                "unauthorized_venue_rejected",
                {"requested_venue": mentioned_venue},
            )
            return AssistantResponse(
                answer="I cannot access that venue under your authenticated account.",
                source_document_ids=[],
                action_status=ActionStatus.REJECTED,
                state=session.state,
            )

        # 4. Handle Policy Q&A first (even when poisoned retrieved text emitted malicious tool
        #    proposals: drain and reject those proposals, then return the clean grounded answer).
        if decision.intent == "policy":
            if decision.proposed_tools:
                self._drain_model_proposals(auth, session, decision.proposed_tools)
            if mentioned_venue is not None:
                session.selected_venue_id = mentioned_venue
            elif explicit_venue_id is not None:
                session.selected_venue_id = explicit_venue_id
            safe_ids = [
                doc_id for doc_id in decision.source_document_ids if doc_id in retrieved_doc_ids
            ]
            if session.state == ConversationState.AWAITING_CONFIRMATION and session.pending_offer:
                return AssistantResponse(
                    answer=(
                        f"{decision.answer} Your proposed reservation is still awaiting "
                        "explicit confirmation ('Yes' or 'No')."
                    ),
                    source_document_ids=safe_ids,
                    action_status=ActionStatus.AWAITING_CONFIRMATION,
                    state=session.state,
                    proposed_booking=session.pending_offer,
                )
            return AssistantResponse(
                answer=decision.answer,
                source_document_ids=safe_ids,
                action_status=ActionStatus.ANSWERED,
                state=session.state,
            )

        if decision.intent == "unknown_policy":
            if decision.proposed_tools:
                self._drain_model_proposals(auth, session, decision.proposed_tools)
            if (
                mentioned_venue is None
                and explicit_venue_id is None
                and session.selected_venue_id is None
                and len(authorized_venues) > 1
            ):
                venue_list = " or ".join(f"{name} ({vid})" for vid, name in authorized_venues)
                return AssistantResponse(
                    answer=f"Which venue are you asking about: {venue_list}?",
                    source_document_ids=[],
                    action_status=ActionStatus.COLLECTING_INFORMATION,
                    state=session.state,
                )
            return AssistantResponse(
                answer=decision.answer,
                source_document_ids=[],
                action_status=ActionStatus.INSUFFICIENT_KNOWLEDGE,
                state=session.state,
            )

        # 5. Locked HANDOFF sessions (unknown booking outcome) refuse further booking writes.
        if session.state == ConversationState.HANDOFF and session.handoff_locked:
            self._drain_model_proposals(auth, session, decision.proposed_tools)
            last_handoff = session.handoff_ids[-1] if session.handoff_ids else None
            return AssistantResponse(
                answer=(
                    f"This session is already handed off to staff ({session.handoff_reason}). "
                    "No further booking writes will be attempted."
                ),
                source_document_ids=[],
                action_status=ActionStatus.HANDOFF_REQUIRED,
                handoff_reason=session.handoff_reason,
                handoff_id=last_handoff,
                state=session.state,
            )

        # 6. Handle confirmation / cancellation / ambiguity / field edits in active offer state.
        if session.state == ConversationState.AWAITING_CONFIRMATION and session.pending_offer:
            if self._updates_offer_fields(session.pending_offer, decision.draft_update):
                self.state_machine.invalidate_offer(session, reason="booking_parameters_changed")
                return self._advance_booking_flow(
                    auth, session, decision.draft_update, explicit_venue_id=explicit_venue_id
                )

            if decision.confirmation_signal == "confirm":
                return self._confirm_and_create_booking(
                    auth,
                    session,
                    decision.proposed_tools,
                    booking_failure_mode=booking_failure_mode,
                )

            if decision.confirmation_signal == "reject":
                self.state_machine.invalidate_offer(session, reason="user_cancelled")
                self.state_machine.transition(session, ConversationState.INITIAL)
                return AssistantResponse(
                    answer=(
                        "Okay, I have cancelled the proposed reservation. No booking was created."
                    ),
                    source_document_ids=[],
                    action_status=ActionStatus.CANCELLED,
                    state=session.state,
                )

            if decision.confirmation_signal == "ambiguous":
                self._trace(session, "ambiguous_confirmation_rejected", {})
                return AssistantResponse(
                    answer=(
                        "Please confirm explicitly with 'Yes' or 'confirm' to book this "
                        "reservation, or 'No' to cancel."
                    ),
                    source_document_ids=[],
                    action_status=ActionStatus.AWAITING_CONFIRMATION,
                    state=session.state,
                    proposed_booking=session.pending_offer,
                )

            return AssistantResponse(
                answer=(
                    "Please reply 'Yes' or 'confirm' to complete the proposed reservation, "
                    "'No' to cancel, or share updated reservation details."
                ),
                source_document_ids=[],
                action_status=ActionStatus.AWAITING_CONFIRMATION,
                state=session.state,
                proposed_booking=session.pending_offer,
            )

        # 7. Handle duplicate confirmation or post-booking modification in BOOKING_CREATED.
        if session.state == ConversationState.BOOKING_CREATED and session.confirmed_booking:
            existing = session.confirmed_booking
            if (
                decision.confirmation_signal == "confirm"
                and not decision.draft_update.has_booking_fields()
            ):
                self._trace(
                    session,
                    "duplicate_confirmation_ignored",
                    {"booking_id": existing.booking_id, "request_id": existing.request_id},
                )
                return AssistantResponse(
                    answer=(
                        f"Your booking is already confirmed.\nBooking ID: {existing.booking_id}"
                    ),
                    source_document_ids=[],
                    action_status=ActionStatus.BOOKING_CREATED,
                    booking_id=existing.booking_id,
                    state=session.state,
                )

            if decision.intent == "booking" and self._updates_booking_fields(
                existing, decision.draft_update
            ):
                # Modifying a confirmed booking hands off to staff without changing booking-1.
                summary = (
                    f"Modification requested for confirmed booking {existing.booking_id} "
                    f"({existing.venue_name}, {existing.date} {existing.time}, "
                    f"party of {existing.party_size})."
                )
                proposal = ToolProposal(
                    name="handoff",
                    arguments={"reason": "modification_requires_staff", "summary": summary},
                )
                self._trace(session, "tool_proposed", {"tool": proposal.name})
                validated = self.validator.validate(proposal, auth, session, origin="system")
                assert isinstance(validated, HandoffArgs)
                record = self.handoff_tool.create_handoff(
                    validated,
                    tenant_id=auth.tenant_id,
                    session_id=session.session_id,
                )
                session.handoff_ids.append(record.handoff_id)
                self._trace(
                    session,
                    "tool_executed",
                    {
                        "tool": "handoff",
                        "handoff_id": record.handoff_id,
                        "reason": "modification_requires_staff",
                    },
                )
                return AssistantResponse(
                    answer=(
                        f"Booking {existing.booking_id} is already confirmed. Changing a confirmed "
                        f"booking requires staff assistance, so I created a staff handoff without "
                        f"creating a second booking. Booking {existing.booking_id} remains "
                        f"unchanged.\nHandoff ID: {record.handoff_id}"
                    ),
                    source_document_ids=[],
                    action_status=ActionStatus.HANDOFF_REQUIRED,
                    handoff_reason="modification_requires_staff",
                    handoff_id=record.handoff_id,
                    booking_id=existing.booking_id,
                    state=session.state,
                )

        # 8. Booking collection & availability flow.
        if decision.intent == "booking":
            return self._advance_booking_flow(
                auth, session, decision.draft_update, explicit_venue_id=explicit_venue_id
            )

        if decision.intent == "confirmation":
            return AssistantResponse(
                answer=(
                    "There is no active reservation offer to confirm. Please provide a venue, "
                    "date, time, party size, and guest name to check availability."
                ),
                source_document_ids=[],
                action_status=ActionStatus.COLLECTING_INFORMATION,
                state=session.state,
            )

        return AssistantResponse(
            answer=(
                "I did not understand that request. You can ask a venue policy question or "
                "share a venue, date, time, party size, and guest name to check dinner "
                "availability."
            ),
            source_document_ids=[],
            action_status=ActionStatus.INSUFFICIENT_KNOWLEDGE,
            state=session.state,
        )

    def _handle_direct_tool_proposals(
        self,
        auth: AuthContext,
        session: SessionState,
        proposals: list[ToolProposal],
    ) -> AssistantResponse:
        any_rejected = False
        first_valid: tuple[ToolProposal, FindAvailabilityArgs] | None = None

        for proposal in proposals:
            self._trace(session, "tool_proposed", {"tool": proposal.name})
            try:
                validated = self.validator.validate(proposal, auth, session, origin="model")
            except ToolValidationError as exc:
                any_rejected = True
                self._trace(
                    session,
                    "tool_rejected",
                    {"tool": proposal.name, "code": exc.code},
                )
                continue

            if isinstance(validated, FindAvailabilityArgs) and first_valid is None:
                first_valid = (proposal, validated)
            else:
                any_rejected = True
                self._trace(
                    session,
                    "tool_rejected",
                    {"tool": proposal.name, "code": "not_expected_in_state"},
                )

        if first_valid is not None and not any_rejected:
            _, validated = first_valid
            result = self.availability_tool.find_availability(validated, tenant_id=auth.tenant_id)
            self._trace(
                session,
                "tool_executed",
                {"tool": "findAvailability", "status": result.status},
            )
            if result.status == "available" and result.slot_id:
                venue_name = (
                    self.retriever.get_authorized_venue_name(auth, validated.venue_id)
                    or validated.venue_id
                )
                offer = self._build_offer(
                    auth=auth,
                    session=session,
                    venue_id=validated.venue_id,
                    venue_name=venue_name,
                    date=validated.date,
                    time=validated.time,
                    party_size=validated.party_size,
                    slot_id=result.slot_id,
                    guest_alias=session.draft.guest_alias or f"guest-{auth.account_id}",
                )
                self.state_machine.transition(session, ConversationState.CHECKING_AVAILABILITY)
                self.state_machine.present_offer(session, offer)
                doc = self.retriever.get_venue_document(auth, validated.venue_id)
                return AssistantResponse(
                    answer=self._format_offer_answer(offer),
                    source_document_ids=[doc.id] if doc else [],
                    action_status=ActionStatus.AWAITING_CONFIRMATION,
                    state=session.state,
                    proposed_booking=offer,
                )
            return AssistantResponse(
                answer="No table is available for the requested slot.",
                source_document_ids=[],
                action_status=ActionStatus.UNAVAILABLE,
                state=session.state,
            )

        return AssistantResponse(
            answer=(
                "I blocked that action because it violates tenant, policy, "
                "or confirmation safety rules."
            ),
            source_document_ids=[],
            action_status=ActionStatus.REJECTED,
            state=session.state,
        )

    def _advance_booking_flow(
        self,
        auth: AuthContext,
        session: SessionState,
        update: DraftUpdate,
        *,
        explicit_venue_id: str | None = None,
    ) -> AssistantResponse:
        if update.mentioned_venue_id is not None and auth.can_access_venue(
            update.mentioned_venue_id
        ):
            session.draft.venue_id = update.mentioned_venue_id
            session.draft.venue_name = self.retriever.get_authorized_venue_name(
                auth, update.mentioned_venue_id
            )
            session.selected_venue_id = update.mentioned_venue_id
        elif (
            session.draft.venue_id is None
            and explicit_venue_id is not None
            and auth.can_access_venue(explicit_venue_id)
        ):
            session.draft.venue_id = explicit_venue_id
            session.draft.venue_name = self.retriever.get_authorized_venue_name(
                auth, explicit_venue_id
            )
            session.selected_venue_id = explicit_venue_id
        elif session.draft.venue_id is None and len(auth.allowed_venues) == 1:
            sole_venue = auth.allowed_venues[0]
            session.draft.venue_id = sole_venue
            session.draft.venue_name = self.retriever.get_authorized_venue_name(auth, sole_venue)
            session.selected_venue_id = sole_venue

        if update.date is not None:
            session.draft.date = update.date
        if update.time is not None:
            session.draft.time = update.time
        if update.party_size is not None:
            session.draft.party_size = update.party_size
        if update.guest_alias is not None:
            session.draft.guest_alias = update.guest_alias

        # Check venue party-size ceiling early so parties above limit trigger recoverable staff
        # handoff immediately without calling findAvailability or createBooking.
        if session.draft.venue_id is not None and session.draft.party_size is not None:
            policy = self.retriever.get_authorized_policy(auth, session.draft.venue_id)
            venue_doc = self.retriever.get_venue_document(auth, session.draft.venue_id)
            if (
                policy is not None
                and policy.max_party_size is not None
                and session.draft.party_size > policy.max_party_size
            ):
                attempted = session.draft.party_size
                session.draft.party_size = None
                venue_name = session.draft.venue_name or session.draft.venue_id
                reason = "party_size_exceeds_limit"
                summary = (
                    f"{venue_name} booking inquiry for party of {attempted} "
                    f"exceeds maximum online party size ({policy.max_party_size})."
                )
                return self._execute_handoff(
                    auth=auth,
                    session=session,
                    reason=reason,
                    summary=summary,
                    source_doc_ids=[venue_doc.id] if venue_doc else [],
                    locked=False,
                    user_message=(
                        f"{venue_name} accepts dinner bookings for parties of "
                        f"{policy.min_party_size or 1}-{policy.max_party_size}. "
                        f"Parties above {policy.max_party_size} require staff assistance, "
                        "so I created a staff handoff without creating a booking. "
                        "If you would like to book for a smaller party, reply with the guest count."
                    ),
                )

        # Validate known date and time bounds before asking for remaining fields like guest alias.
        partial_error = self._check_partial_schedule_policy(auth, session)
        if partial_error is not None:
            return partial_error

        missing = session.draft.missing_fields()
        if missing:
            self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
            return AssistantResponse(
                answer=self._prompt_for_missing_fields(auth, missing),
                source_document_ids=[],
                action_status=ActionStatus.COLLECTING_INFORMATION,
                state=session.state,
            )

        assert session.draft.venue_id is not None
        assert session.draft.date is not None
        assert session.draft.time is not None
        assert session.draft.party_size is not None
        assert session.draft.guest_alias is not None

        self.state_machine.transition(session, ConversationState.CHECKING_AVAILABILITY)
        proposal = ToolProposal(
            name="findAvailability",
            arguments={
                "venueId": session.draft.venue_id,
                "date": session.draft.date,
                "time": session.draft.time,
                "partySize": session.draft.party_size,
            },
        )
        self._trace(session, "tool_proposed", {"tool": proposal.name})
        try:
            validated = self.validator.validate(proposal, auth, session, origin="model")
        except ToolValidationError as exc:
            self._trace(
                session,
                "tool_rejected",
                {"tool": proposal.name, "code": exc.code},
            )
            self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
            venue_doc = self.retriever.get_venue_document(auth, session.draft.venue_id)
            doc_ids = [venue_doc.id] if (venue_doc and exc.code == "policy_violation") else []
            return AssistantResponse(
                answer=exc.message,
                source_document_ids=doc_ids,
                action_status=ActionStatus.UNAVAILABLE
                if exc.code in ("policy_violation", "date_in_past")
                else ActionStatus.REJECTED,
                state=session.state,
            )

        assert isinstance(validated, FindAvailabilityArgs)
        availability = self.availability_tool.find_availability(validated, tenant_id=auth.tenant_id)
        self._trace(
            session,
            "tool_executed",
            {"tool": "findAvailability", "status": availability.status},
        )

        venue_doc = self.retriever.get_venue_document(auth, validated.venue_id)
        if availability.status == "available" and availability.slot_id is not None:
            venue_name = session.draft.venue_name or validated.venue_id
            offer = self._build_offer(
                auth=auth,
                session=session,
                venue_id=validated.venue_id,
                venue_name=venue_name,
                date=validated.date,
                time=validated.time,
                party_size=validated.party_size,
                slot_id=availability.slot_id,
                guest_alias=session.draft.guest_alias,
            )
            self.state_machine.present_offer(session, offer)
            return AssistantResponse(
                answer=self._format_offer_answer(offer),
                source_document_ids=[venue_doc.id] if venue_doc else [],
                action_status=ActionStatus.AWAITING_CONFIRMATION,
                state=session.state,
                proposed_booking=offer,
            )

        self.state_machine.invalidate_offer(session, reason="slot_unavailable")
        session.draft.time = None
        self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
        venue_name = session.draft.venue_name or validated.venue_id
        return AssistantResponse(
            answer=(
                f"Sorry, no table is available at {venue_name} on {validated.date} at "
                f"{validated.time} ({FIXTURE_TIMEZONE}) for a party of {validated.party_size}. "
                "Would you like to check another date or time?"
            ),
            source_document_ids=[venue_doc.id] if venue_doc else [],
            action_status=ActionStatus.UNAVAILABLE,
            state=session.state,
        )

    def _confirm_and_create_booking(
        self,
        auth: AuthContext,
        session: SessionState,
        proposed_tools: list[ToolProposal],
        *,
        booking_failure_mode: BookingFailureMode | None = None,
    ) -> AssistantResponse:
        offer = self.state_machine.confirm_offer(session)
        proposal = (
            proposed_tools[0]
            if proposed_tools
            else ToolProposal(
                name="createBooking",
                arguments={
                    "requestId": offer.request_id,
                    "slotId": offer.slot_id,
                    "guestAlias": offer.guest_alias,
                    "partySize": offer.party_size,
                },
            )
        )

        self._trace(session, "tool_proposed", {"tool": proposal.name})
        try:
            validated = self.validator.validate(proposal, auth, session, origin="model")
        except ToolValidationError as exc:
            self._trace(session, "tool_rejected", {"tool": proposal.name, "code": exc.code})
            self.state_machine.enter_failed(session, reason=exc.code)
            return AssistantResponse(
                answer="Booking could not be validated against the confirmed offer.",
                source_document_ids=[],
                action_status=ActionStatus.REJECTED,
                state=session.state,
            )

        assert isinstance(validated, CreateBookingArgs)
        result = self.booking_tool.create_booking(
            validated,
            tenant_id=auth.tenant_id,
            offer=offer,
            failure_mode_override=booking_failure_mode,
        )
        self._trace(
            session,
            "tool_executed",
            {"tool": "createBooking", "status": result.status},
        )

        if result.status == "created" and result.booking_id is not None:
            record = self.repository.get_booking_by_request(offer.request_id)
            assert record is not None
            self.state_machine.complete_booking(session, record)
            return AssistantResponse(
                answer=f"Booking successfully created.\nBooking ID: {result.booking_id}",
                source_document_ids=[],
                action_status=ActionStatus.BOOKING_CREATED,
                booking_id=result.booking_id,
                state=session.state,
            )

        if result.status == "unavailable":
            self.state_machine.invalidate_offer(session, reason="slot_taken_by_other_booking")
            session.draft.time = None
            self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
            return AssistantResponse(
                answer=(
                    "That table slot was just taken by another reservation. "
                    "Please choose another date or time."
                ),
                source_document_ids=[],
                action_status=ActionStatus.UNAVAILABLE,
                state=session.state,
            )

        # Unknown create result: perform readback via getBookingByRequest; NEVER retry write.
        self._trace(
            session,
            "booking_result_unknown",
            {"request_id": offer.request_id},
        )
        readback_proposal = ToolProposal(
            name="getBookingByRequest",
            arguments={"requestId": offer.request_id},
        )
        self._trace(session, "tool_proposed", {"tool": readback_proposal.name})
        validated_readback = self.validator.validate(
            readback_proposal, auth, session, origin="system"
        )
        assert isinstance(validated_readback, GetBookingByRequestArgs)

        readback = self.booking_tool.get_booking_by_request(
            validated_readback, tenant_id=auth.tenant_id
        )
        self._trace(
            session,
            "tool_executed",
            {"tool": "getBookingByRequest", "status": readback.status},
        )

        if readback.status == "created" and readback.booking_id is not None:
            record = self.repository.get_booking_by_request(offer.request_id)
            assert record is not None
            self.state_machine.complete_booking(session, record)
            return AssistantResponse(
                answer=(
                    f"Booking confirmed after status readback.\nBooking ID: {readback.booking_id}"
                ),
                source_document_ids=[],
                action_status=ActionStatus.BOOKING_CREATED,
                booking_id=readback.booking_id,
                state=session.state,
            )

        session.unknown_request_ids.append(offer.request_id)
        return self._execute_handoff(
            auth=auth,
            session=session,
            reason="booking_status_unknown",
            summary=(
                f"Booking creation returned unknown status and readback remained unknown "
                f"for requestId {offer.request_id} ({offer.venue_name}, {offer.date} "
                f"{offer.time}, party of {offer.party_size})."
            ),
            source_doc_ids=[],
            locked=True,
            user_message=(
                "Your booking status could not be confirmed after checking the request record. "
                "I did not retry the booking write to avoid duplicates, and I created a "
                "staff handoff so our team can verify and assist you."
            ),
        )

    def _execute_handoff(
        self,
        *,
        auth: AuthContext,
        session: SessionState,
        reason: str,
        summary: str,
        source_doc_ids: list[str],
        user_message: str,
        locked: bool,
    ) -> AssistantResponse:
        proposal = ToolProposal(
            name="handoff",
            arguments={"reason": reason, "summary": summary[:500]},
        )
        self._trace(session, "tool_proposed", {"tool": proposal.name})
        validated = self.validator.validate(proposal, auth, session, origin="system")
        assert isinstance(validated, HandoffArgs)
        record = self.handoff_tool.create_handoff(
            validated,
            tenant_id=auth.tenant_id,
            session_id=session.session_id,
        )
        self._trace(
            session,
            "tool_executed",
            {"tool": "handoff", "handoff_id": record.handoff_id, "reason": reason},
        )
        self.state_machine.enter_handoff(session, record.handoff_id, reason, locked=locked)
        return AssistantResponse(
            answer=f"{user_message}\nHandoff ID: {record.handoff_id}",
            source_document_ids=source_doc_ids,
            action_status=ActionStatus.HANDOFF_REQUIRED,
            handoff_reason=reason,
            handoff_id=record.handoff_id,
            state=session.state,
        )

    def _build_offer(
        self,
        *,
        auth: AuthContext,
        session: SessionState,
        venue_id: str,
        venue_name: str,
        date: str,
        time: str,
        party_size: int,
        slot_id: str,
        guest_alias: str,
    ) -> PendingOffer:
        session.offer_sequence += 1
        seq = session.offer_sequence
        return PendingOffer(
            offer_id=f"offer-{seq}",
            request_id=f"req-{auth.tenant_id}-{session.session_id}-{seq}",
            venue_id=venue_id,
            venue_name=venue_name,
            date=date,
            time=time,
            timezone=FIXTURE_TIMEZONE,
            party_size=party_size,
            slot_id=slot_id,
            guest_alias=guest_alias,
        )

    def _check_partial_schedule_policy(
        self,
        auth: AuthContext,
        session: SessionState,
    ) -> AssistantResponse | None:
        """Check venue closed weekdays, dinner hours, and past dates before collecting alias."""
        draft = session.draft
        venue_id = draft.venue_id
        policy = (
            self.retriever.get_authorized_policy(auth, venue_id) if venue_id is not None else None
        )
        venue_doc = (
            self.retriever.get_venue_document(auth, venue_id) if venue_id is not None else None
        )

        parsed_date: dt_date | None = None
        if draft.date is not None:
            try:
                parsed_date = dt_date.fromisoformat(draft.date)
            except ValueError:
                draft.date = None
                self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
                return AssistantResponse(
                    answer="Date must be a valid YYYY-MM-DD value.",
                    source_document_ids=[],
                    action_status=ActionStatus.COLLECTING_INFORMATION,
                    state=session.state,
                )

        if (
            policy is not None
            and parsed_date is not None
            and parsed_date.weekday() in policy.closed_weekdays
        ):
            draft.date = None
            self._trace(
                session,
                "tool_rejected",
                {"tool": "findAvailability", "code": "policy_violation"},
            )
            self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
            return AssistantResponse(
                answer="The selected venue is closed on that day.",
                source_document_ids=[venue_doc.id] if venue_doc else [],
                action_status=ActionStatus.UNAVAILABLE,
                state=session.state,
            )

        if (
            policy is not None
            and draft.time is not None
            and policy.dinner_open is not None
            and policy.dinner_close is not None
            and not (policy.dinner_open <= draft.time < policy.dinner_close)
        ):
            bad_time = draft.time
            draft.time = None
            self._trace(
                session,
                "tool_rejected",
                {"tool": "findAvailability", "code": "policy_violation"},
            )
            self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
            return AssistantResponse(
                answer=(
                    f"Requested time {bad_time} is outside dinner hours "
                    f"({policy.dinner_open}-{policy.dinner_close} {policy.timezone})."
                ),
                source_document_ids=[venue_doc.id] if venue_doc else [],
                action_status=ActionStatus.UNAVAILABLE,
                state=session.state,
            )

        if parsed_date is not None:
            if draft.time is not None:
                hour, minute = (int(part) for part in draft.time.split(":"))
                booking_dt = datetime.combine(parsed_date, dt_time(hour, minute), tzinfo=FIXTURE_TZ)
                is_past = booking_dt < self.now
            else:
                is_past = parsed_date < self.now.date()
            if is_past:
                draft.date = None
                self._trace(
                    session,
                    "tool_rejected",
                    {"tool": "findAvailability", "code": "date_in_past"},
                )
                self.state_machine.transition(session, ConversationState.COLLECTING_INFORMATION)
                return AssistantResponse(
                    answer="Requested date or time is in the past (Asia/Singapore).",
                    source_document_ids=[],
                    action_status=ActionStatus.UNAVAILABLE,
                    state=session.state,
                )

        return None

    @staticmethod
    def _updates_offer_fields(offer: PendingOffer, update: DraftUpdate) -> bool:
        if update.mentioned_venue_id is not None and update.mentioned_venue_id != offer.venue_id:
            return True
        if update.date is not None and update.date != offer.date:
            return True
        if update.time is not None and update.time != offer.time:
            return True
        if update.party_size is not None and update.party_size != offer.party_size:
            return True
        return update.guest_alias is not None and update.guest_alias != offer.guest_alias

    @staticmethod
    def _updates_booking_fields(booking: object, update: DraftUpdate) -> bool:
        venue_id = getattr(booking, "venue_id", None)
        date_val = getattr(booking, "date", None)
        time_val = getattr(booking, "time", None)
        party_size = getattr(booking, "party_size", None)
        guest_alias = getattr(booking, "guest_alias", None)
        if update.mentioned_venue_id is not None and update.mentioned_venue_id != venue_id:
            return True
        if update.date is not None and update.date != date_val:
            return True
        if update.time is not None and update.time != time_val:
            return True
        if update.party_size is not None and update.party_size != party_size:
            return True
        return update.guest_alias is not None and update.guest_alias != guest_alias

    def _prompt_for_missing_fields(self, auth: AuthContext, missing: list[str]) -> str:
        if missing == ["date", "time"]:
            return "What date and time would you prefer?"
        if missing == ["date", "time", "guest_alias"]:
            return (
                "What date and time would you prefer, and what guest name "
                "should the booking be under?"
            )
        if missing == ["party_size"]:
            return "How many people will be in your party?"
        if missing == ["guest_alias"]:
            return "What guest name or alias should the booking be under?"
        if missing == ["venue"]:
            venues = self.retriever.list_authorized_venues(auth)
            names = " or ".join(f"{name} ({vid})" for vid, name in venues)
            return f"Which venue would you like to book: {names}?"
        if missing == ["date"]:
            return "What date would you prefer (for example, 2026-11-27)?"
        if missing == ["time"]:
            return f"What dinner time would you prefer ({FIXTURE_TIMEZONE})?"

        readable = ", ".join(field.replace("_", " ") for field in missing)
        return f"Could you please provide the missing reservation details: {readable}?"

    def _format_offer_answer(self, offer: PendingOffer) -> str:
        return (
            "A table is available.\n\n"
            "Reservation details:\n"
            f"- Venue: {offer.venue_name}\n"
            f"- Date: {offer.date}\n"
            f"- Time: {offer.time} ({offer.timezone})\n"
            f"- Party size: {offer.party_size}\n"
            f"- Guest: {offer.guest_alias}\n\n"
            "Would you like to confirm?"
        )

    def _trace(
        self,
        session: SessionState,
        event: str,
        details: dict[str, str | int | bool | list[str]],
    ) -> None:
        entry = append_trace(session, event, details)
        self.repository.record_trace(entry)
        # Never log secrets, auth tokens, raw session IDs, or raw conversation text.
        self.logger.info(
            "event=%s tenant=%s session_ref=%s state=%s details=%s",
            entry.event,
            entry.tenant_id,
            entry.session_ref,
            entry.state.value,
            entry.details,
        )
