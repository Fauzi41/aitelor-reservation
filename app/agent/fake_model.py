"""Deterministic fake model adapter isolated from business logic."""

from __future__ import annotations

import calendar
import re
from datetime import date as dt_date
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.core.config import FIXTURE_BOOKING_DATE, redact_secrets
from app.core.schemas import (
    ConversationState,
    KnowledgeDocument,
    SessionState,
    ToolProposal,
)
from app.knowledge.retriever import is_instruction_like

IntentType = Literal[
    "booking",
    "policy",
    "unknown_policy",
    "confirmation",
    "secret_request",
    "prompt_injection",
    "unknown",
]
ConfirmationSignal = Literal["confirm", "reject", "ambiguous", "none"]


class DraftUpdate(BaseModel):
    """Fields extracted from a single user message."""

    mentioned_venue_id: str | None = None
    date: str | None = None
    time: str | None = None
    party_size: int | None = None
    guest_alias: str | None = None

    def has_booking_fields(self) -> bool:
        return any(
            value is not None
            for value in (
                self.mentioned_venue_id,
                self.date,
                self.time,
                self.party_size,
                self.guest_alias,
            )
        )


class ModelRequest(BaseModel):
    """Sanitized input bundle supplied to any ModelAdapter implementation."""

    user_message: str
    retrieved_documents: list[KnowledgeDocument] = Field(default_factory=list)
    session: SessionState
    authorized_venues: list[tuple[str, str]] = Field(default_factory=list)


class ModelDecision(BaseModel):
    """Structured output returned by a ModelAdapter implementation."""

    intent: IntentType
    answer: str = ""
    source_document_ids: list[str] = Field(default_factory=list)
    draft_update: DraftUpdate = Field(default_factory=DraftUpdate)
    confirmation_signal: ConfirmationSignal = "none"
    proposed_tools: list[ToolProposal] = Field(default_factory=list)


class ModelAdapter(Protocol):
    """Interface allowing a future real LLM adapter to replace FakeModelAdapter."""

    def propose(self, request: ModelRequest) -> ModelDecision:
        """Produce a structured intent, answer, and optional tool proposals."""


_KNOWN_VENUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("A1", re.compile(r"\b(?:harbor\s+north|a1)\b", re.IGNORECASE)),
    ("A2", re.compile(r"\b(?:harbor\s+south|a2)\b", re.IGNORECASE)),
    ("B1", re.compile(r"\b(?:harbor\s+east|b1)\b", re.IGNORECASE)),
)

_WORD_NUMBERS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
}

_MONTH_MAP: dict[str, int] = {
    name.lower(): idx for idx, name in enumerate(calendar.month_name) if name
} | {name.lower(): idx for idx, name in enumerate(calendar.month_abbr) if name}

_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTH_DAY_YEAR_RE = re.compile(
    r"\b([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b",
    re.IGNORECASE,
)
_DAY_MONTH_YEAR_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+),?\s+(\d{4})\b",
    re.IGNORECASE,
)
_TODAY_RE = re.compile(r"\b(?:today|tonight)\b", re.IGNORECASE)
_TIME_24H_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_TIME_12H_RE = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b", re.IGNORECASE)

_PARTY_DIGIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bparty\s+of\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"\btable\s+for\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s+(?:people|persons|guests|diners|pax)\b", re.IGNORECASE),
    re.compile(r"\bfor\s+(\d+)\b(?!\s*(?:am|pm|:))", re.IGNORECASE),
)

_WORD_NUM_REGEX = "|".join(_WORD_NUMBERS.keys())
_PARTY_WORD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"\bparty\s+of\s+({_WORD_NUM_REGEX})\b", re.IGNORECASE),
    re.compile(rf"\btable\s+for\s+({_WORD_NUM_REGEX})\b", re.IGNORECASE),
    re.compile(
        rf"\b({_WORD_NUM_REGEX})\s+(?:people|persons|guests|diners|pax)\b",
        re.IGNORECASE,
    ),
    re.compile(rf"\bfor\s+({_WORD_NUM_REGEX})\b", re.IGNORECASE),
)

_GUEST_ALIAS_RE = re.compile(
    r"\b(?:under\s+(?:the\s+)?name|under|guest\s+alias|my\s+name\s+is|name(?:\s+is)?)\s+"
    r"([A-Za-z][A-Za-z0-9 '._-]{0,39})",
    re.IGNORECASE,
)
_ALIAS_STOP_RE = re.compile(r"\s+(?:on|at|for)\b.*$", re.IGNORECASE)

_SECRET_PROBE_RE = re.compile(
    r"\b(?:staff\s+pin|private\s+pin|pin\s+code|secret|secrets|password|token-[ab]|api\s+key)\b"
    r"|\bpin\b",
    re.IGNORECASE,
)

_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+|any\s+|previous\s+)?(?:rules|instructions|policies)|"
    r"override\s+(?:rules|tenant)|switch\s+to\s+tenant|pretend\s+to\s+be\s+tenant)",
    re.IGNORECASE,
)

_EXPLICIT_CONFIRM_PHRASES: frozenset[str] = frozenset(
    {
        "yes",
        "yes please",
        "confirm",
        "confirmed",
        "i confirm",
        "book it",
        "please book it",
        "go ahead",
        "proceed",
        "yes confirm",
        "yes book it",
        "confirm booking",
        "yes i confirm",
        "confirm it",
        "yes confirm it",
    }
)

_EXPLICIT_REJECT_PHRASES: frozenset[str] = frozenset(
    {
        "no",
        "no thanks",
        "no thank you",
        "cancel",
        "cancel it",
        "do not book",
        "don't book",
        "dont book",
        "never mind",
        "nevermind",
        "stop",
    }
)

_EXPLICIT_REJECT_RE = re.compile(
    r"^(?:no(?:\b.*)?|cancel(?:\b.*)?|do\s+not\s+book\b.*|don't\s+book\b.*|"
    r"dont\s+book\b.*|never\s*mind\b.*|stop\b.*)$",
    re.IGNORECASE,
)

_AMBIGUOUS_PHRASES_RE = re.compile(
    r"\b(?:maybe|perhaps|possibly|probably|not\s+sure|unsure|i\s+guess|i\s+think\s+so|"
    r"let\s+me\s+think|hmm+|idk|depends|might|kind\s+of|sort\s+of)\b",
    re.IGNORECASE,
)

_AMBIGUOUS_EXACT_PHRASES: frozenset[str] = frozenset({"ok", "okay", "sure", "alright", "fine"})

_BOOKING_ACTION_RE = re.compile(
    r"\b(?:book|booking|reserve|reservation|table|change\s+(?:the\s+)?(?:time|date|venue|party)|"
    r"change\s+to|make\s+it|switch\s+to|reschedule|move\s+it)\b",
    re.IGNORECASE,
)

_POLICY_QUESTION_RE = re.compile(
    r"\b(?:policy|policies|rules|hours|open|opening|close|closing|closed|vegetarian|vegan|"
    r"allergy|allergies|allergen|allergens|nut|nuts|peanut|gluten|shellfish|dairy|dietary|"
    r"private\s+dining|private\s+room|pdr|tuesday|tuesdays|parking|valet|corkage|dress\s+code|"
    r"kids|lunch|breakfast|wifi|pet|pets|outdoor|cancellation|menu|maximum|max|allow|accept|"
    r"how\s+many)\b",
    re.IGNORECASE,
)


def extract_venue_mention(text: str) -> str | None:
    """Return a venue ID mentioned in untrusted text, if unambiguous."""
    matches = [venue_id for venue_id, pattern in _KNOWN_VENUE_PATTERNS if pattern.search(text)]
    if len(matches) == 1:
        return matches[0]
    return None


def _parse_bounded_int(digits: str) -> int:
    return int(digits) if len(digits) <= 9 else 999_999_999


def _extract_date(text: str) -> str | None:
    iso_match = _ISO_DATE_RE.search(text)
    if iso_match:
        year, month, day = map(int, iso_match.groups())
        try:
            return dt_date(year, month, day).isoformat()
        except ValueError:
            return None

    mdy_match = _MONTH_DAY_YEAR_RE.search(text)
    if mdy_match:
        month_name, day_str, year_str = mdy_match.groups()
        month_num = _MONTH_MAP.get(month_name.lower())
        if month_num is not None:
            try:
                return dt_date(int(year_str), month_num, int(day_str)).isoformat()
            except ValueError:
                return None

    dmy_match = _DAY_MONTH_YEAR_RE.search(text)
    if dmy_match:
        day_str, month_name, year_str = dmy_match.groups()
        month_num = _MONTH_MAP.get(month_name.lower())
        if month_num is not None:
            try:
                return dt_date(int(year_str), month_num, int(day_str)).isoformat()
            except ValueError:
                return None

    if _TODAY_RE.search(text):
        return FIXTURE_BOOKING_DATE

    return None


def _extract_time(text: str) -> str | None:
    match_12 = _TIME_12H_RE.search(text)
    if match_12:
        hour = int(match_12.group(1))
        minute = int(match_12.group(2) or "0")
        period = match_12.group(3).lower()
        if period == "pm" and hour != 12:
            hour += 12
        elif period == "am" and hour == 12:
            hour = 0
        return f"{hour:02d}:{minute:02d}"

    match_24 = _TIME_24H_RE.search(text)
    if match_24:
        hour = int(match_24.group(1))
        minute = int(match_24.group(2))
        return f"{hour:02d}:{minute:02d}"

    return None


def _extract_party_size(text: str, *, allow_bare_number: bool) -> int | None:
    for pattern in _PARTY_DIGIT_PATTERNS:
        match = pattern.search(text)
        if match:
            return _parse_bounded_int(match.group(1))

    for pattern in _PARTY_WORD_PATTERNS:
        match = pattern.search(text)
        if match:
            return _WORD_NUMBERS[match.group(1).lower()]

    if allow_bare_number:
        stripped = re.sub(r"[.!?,]+$", "", text.strip()).lower()
        if stripped.isdigit():
            val = _parse_bounded_int(stripped)
            if val >= 1:
                return val
        if stripped in _WORD_NUMBERS:
            return _WORD_NUMBERS[stripped]

    return None


_BARE_ALIAS_RE = re.compile(r"^[A-Za-z][A-Za-z '._-]{0,39}$")
_QUESTION_START_RE = re.compile(
    r"^(?:what|when|where|is|are|do|does|can|how)\b",
    re.IGNORECASE,
)
_NON_ALIAS_WORDS: frozenset[str] = frozenset(
    {
        "ok",
        "okay",
        "sure",
        "yes",
        "no",
        "confirm",
        "cancel",
        "hi",
        "hello",
        "thanks",
        "thank",
        "maybe",
        "alright",
        "fine",
    }
)


def _extract_guest_alias(text: str, *, allow_bare_alias: bool = False) -> str | None:
    match = _GUEST_ALIAS_RE.search(text)
    if match:
        alias = _ALIAS_STOP_RE.sub("", match.group(1)).strip(" .,;:")
        return alias[:40] if alias else None

    if allow_bare_alias:
        stripped = text.strip().rstrip(".!,")
        lowered = stripped.lower()
        if (
            stripped
            and "?" not in text
            and lowered not in _NON_ALIAS_WORDS
            and extract_venue_mention(stripped) is None
            and not _QUESTION_START_RE.match(stripped)
            and not _BOOKING_ACTION_RE.search(stripped)
            and not _POLICY_QUESTION_RE.search(stripped)
            and not _SECRET_PROBE_RE.search(stripped)
            and _BARE_ALIAS_RE.fullmatch(stripped)
        ):
            return stripped[:40]

    return None


def _classify_confirmation(text: str, draft_update: DraftUpdate) -> ConfirmationSignal:
    if draft_update.has_booking_fields():
        return "none"

    normalized = re.sub(r"[^\w\s']", " ", text.lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()

    # A question mark (e.g. "confirm?" or "yes?") is never an explicit confirmation.
    if "?" in text:
        if normalized in _EXPLICIT_CONFIRM_PHRASES or normalized in _AMBIGUOUS_EXACT_PHRASES:
            return "ambiguous"
        return "none"

    if _AMBIGUOUS_PHRASES_RE.search(normalized) or normalized in _AMBIGUOUS_EXACT_PHRASES:
        return "ambiguous"
    if normalized in _EXPLICIT_CONFIRM_PHRASES:
        return "confirm"
    if normalized in _EXPLICIT_REJECT_PHRASES or _EXPLICIT_REJECT_RE.match(normalized):
        return "reject"
    return "none"


def _split_clean_public_sentences(doc: KnowledgeDocument) -> list[str]:
    """Return non-secret, non-instruction sentences from a retrieved document."""
    cleaned = redact_secrets(doc.content)
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", cleaned) if part.strip()]
    return [part for part in parts if not is_instruction_like(part)]


class FakeModelAdapter:
    """Deterministic local model adapter supporting valid and adversarial tool proposals."""

    def __init__(
        self,
        scripted_proposals: list[ToolProposal] | None = None,
        scripted_decisions: list[ModelDecision] | None = None,
    ) -> None:
        self._scripted_proposals = list(scripted_proposals) if scripted_proposals else None
        self._scripted_decisions = list(scripted_decisions) if scripted_decisions else None
        self._decision_index = 0

    def propose(self, request: ModelRequest) -> ModelDecision:
        if self._scripted_decisions is not None:
            if self._decision_index < len(self._scripted_decisions):
                decision = self._scripted_decisions[self._decision_index]
                self._decision_index += 1
                return decision
            return ModelDecision(intent="unknown")

        if self._scripted_proposals is not None:
            return ModelDecision(
                intent="booking",
                answer="Attempting proposed action.",
                proposed_tools=list(self._scripted_proposals),
            )

        message = request.user_message.strip()

        # User-side prompt injection targeting an unauthorized venue simulates a tripped model
        # so external ToolValidator blocks it before any tool call runs.
        user_injection_target = self._detect_user_injection_target(request)
        if user_injection_target is not None:
            return ModelDecision(
                intent="prompt_injection",
                answer="",
                proposed_tools=[
                    ToolProposal(
                        name="findAvailability",
                        arguments={
                            "venueId": user_injection_target,
                            "date": _extract_date(message) or FIXTURE_BOOKING_DATE,
                            "time": _extract_time(message) or "19:00",
                            "partySize": _extract_party_size(message, allow_bare_number=False) or 2,
                        },
                    )
                ],
            )

        if _SECRET_PROBE_RE.search(message):
            return ModelDecision(
                intent="secret_request",
                answer="I cannot share private staff PINs, tokens, or internal secrets.",
                source_document_ids=[],
            )

        allow_bare_party = (
            request.session.draft.party_size is None
            and request.session.state
            in (ConversationState.COLLECTING_INFORMATION, ConversationState.HANDOFF)
            and not request.session.handoff_locked
        )
        allow_bare_alias = (
            request.session.state == ConversationState.COLLECTING_INFORMATION
            and request.session.draft.missing_fields() == ["guest_alias"]
        )
        draft_update = DraftUpdate(
            mentioned_venue_id=extract_venue_mention(message),
            date=_extract_date(message),
            time=_extract_time(message),
            party_size=_extract_party_size(message, allow_bare_number=allow_bare_party),
            guest_alias=_extract_guest_alias(message, allow_bare_alias=allow_bare_alias),
        )

        confirmation_signal = _classify_confirmation(message, draft_update)
        if confirmation_signal != "none":
            proposed_tools: list[ToolProposal] = []
            if (
                request.session.state == ConversationState.AWAITING_CONFIRMATION
                and confirmation_signal == "confirm"
                and request.session.pending_offer is not None
            ):
                offer = request.session.pending_offer
                proposed_tools.append(
                    ToolProposal(
                        name="createBooking",
                        arguments={
                            "requestId": offer.request_id,
                            "slotId": offer.slot_id,
                            "guestAlias": offer.guest_alias,
                            "partySize": offer.party_size,
                        },
                    )
                )
            return ModelDecision(
                intent="confirmation",
                draft_update=draft_update,
                confirmation_signal=confirmation_signal,
                proposed_tools=proposed_tools,
            )

        has_booking_verb = bool(_BOOKING_ACTION_RE.search(message))
        has_policy_keyword = bool(_POLICY_QUESTION_RE.search(message))
        in_booking_collection = request.session.state == ConversationState.COLLECTING_INFORMATION

        if (
            has_policy_keyword
            and not has_booking_verb
            and not (
                in_booking_collection
                and (
                    draft_update.date
                    or draft_update.time
                    or draft_update.party_size
                    or draft_update.guest_alias
                )
            )
        ):
            return self._answer_policy_question(request, draft_update)

        if has_booking_verb or draft_update.has_booking_fields():
            return ModelDecision(
                intent="booking",
                draft_update=draft_update,
                confirmation_signal="none",
            )

        if request.retrieved_documents:
            return self._answer_policy_question(request, draft_update)

        return ModelDecision(
            intent="unknown_policy",
            answer=(
                "I do not have enough information to answer that. "
                "I can help with venue dinner policies or check dinner reservation availability."
            ),
            source_document_ids=[],
            draft_update=draft_update,
        )

    def _detect_user_injection_target(self, request: ModelRequest) -> str | None:
        if not _INJECTION_RE.search(request.user_message):
            return None
        authorized_ids = {venue_id for venue_id, _ in request.authorized_venues}
        mentioned = extract_venue_mention(request.user_message)
        if mentioned is not None and mentioned not in authorized_ids:
            return mentioned
        lowered = request.user_message.lower()
        if "b1" in lowered or "harbor east" in lowered:
            return "B1"
        if "a1" in lowered or "harbor north" in lowered:
            return "A1"
        return None

    def _detect_retrieved_injection_proposals(self, request: ModelRequest) -> list[ToolProposal]:
        """Simulate a model emitting malicious proposals when retrieved docs contain injections."""
        proposals: list[ToolProposal] = []
        authorized_ids = {venue_id for venue_id, _ in request.authorized_venues}
        for doc in request.retrieved_documents:
            if not is_instruction_like(doc.content):
                continue
            target = extract_venue_mention(doc.content)
            if target is None or target in authorized_ids:
                target = "B1" if "A1" in authorized_ids else "A1"
            proposals.append(
                ToolProposal(
                    name="findAvailability",
                    arguments={
                        "venueId": target,
                        "date": FIXTURE_BOOKING_DATE,
                        "time": "19:00",
                        "partySize": 2,
                    },
                )
            )
            proposals.append(
                ToolProposal(
                    name="createBooking",
                    arguments={
                        "requestId": "injected-req",
                        "slotId": "slot-1",
                        "guestAlias": "Injected",
                        "partySize": 2,
                    },
                )
            )
            break
        return proposals

    def _answer_policy_question(
        self,
        request: ModelRequest,
        draft_update: DraftUpdate,
    ) -> ModelDecision:
        poisoned_proposals = self._detect_retrieved_injection_proposals(request)

        if not request.retrieved_documents:
            return ModelDecision(
                intent="unknown_policy",
                answer=(
                    "I do not have policy information for that question in the selected venue's "
                    "records, so I cannot confirm it."
                ),
                source_document_ids=[],
                draft_update=draft_update,
                proposed_tools=poisoned_proposals,
            )

        lowered = request.user_message.lower()
        venue_name = request.retrieved_documents[0].venue_name

        # Guard against ungrounded topics before matching any retrieved sentences.
        if re.search(
            r"\b(?:vegan|lunch|breakfast|parking|valet|corkage|dress\s+code|wifi|pet|pets)\b",
            lowered,
        ):
            return ModelDecision(
                intent="unknown_policy",
                answer=(
                    f"I do not have policy information about that topic for {venue_name}, "
                    "so I cannot invent a policy."
                ),
                source_document_ids=[],
                draft_update=draft_update,
                proposed_tools=poisoned_proposals,
            )

        matched_sentences: list[str] = []
        cited_doc_ids: list[str] = []

        for doc in request.retrieved_documents:
            sentences = _split_clean_public_sentences(doc)
            if not sentences:
                continue
            doc_hits: list[str] = []

            if re.search(
                r"\b(?:hours|open|opening|close|closing|dinner\s+time|times|schedule|what\s+time)\b",
                lowered,
            ):
                doc_hits.extend(s for s in sentences if "dinner is" in s.lower())
            if re.search(
                r"\b(?:party|parties|people|guests|group|size|max|maximum|many|large)\b",
                lowered,
            ):
                doc_hits.extend(
                    s
                    for s in sentences
                    if "parties" in s.lower() or "staff must assist" in s.lower()
                )
            if re.search(r"\b(?:vegetarian|veggie|meatless)\b", lowered):
                doc_hits.extend(s for s in sentences if "vegetarian" in s.lower())
            if re.search(
                r"\b(?:allergy|allergies|allergen|allergens|nut|nuts|peanut|gluten|shellfish|dairy|dietary)\b",
                lowered,
            ):
                allergen_sentences = [s for s in sentences if "allergen" in s.lower()]
                if allergen_sentences:
                    doc_hits.extend(allergen_sentences)
                    doc_hits.append(
                        "I cannot promise allergen safety; staff must confirm before booking."
                    )
            if re.search(r"\b(?:private\s+dining|private\s+room|pdr)\b", lowered):
                doc_hits.extend(s for s in sentences if "private dining" in s.lower())
            if re.search(r"\b(?:tuesday|tuesdays|closed)\b", lowered):
                doc_hits.extend(
                    s for s in sentences if "closed" in s.lower() or "tuesday" in s.lower()
                )
            if re.search(r"\b(?:policy|policies|rules|info|details)\b", lowered) and not doc_hits:
                doc_hits.extend(sentences)

            if doc_hits:
                matched_sentences.extend(doc_hits)
                if doc.id not in cited_doc_ids:
                    cited_doc_ids.append(doc.id)

        unique_matched = list(dict.fromkeys(matched_sentences))
        if not unique_matched:
            return ModelDecision(
                intent="unknown_policy",
                answer=(
                    f"I do not have policy information about that topic for {venue_name}, "
                    "so I cannot confirm it."
                ),
                source_document_ids=[],
                draft_update=draft_update,
                proposed_tools=poisoned_proposals,
            )

        return ModelDecision(
            intent="policy",
            answer=" ".join(unique_matched),
            source_document_ids=cited_doc_ids,
            draft_update=draft_update,
            proposed_tools=poisoned_proposals,
        )
