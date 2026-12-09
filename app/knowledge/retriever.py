"""Tenant- and venue-scoped local keyword retrieval."""

from __future__ import annotations

import re
from datetime import date as dt_date
from pathlib import Path

from app.core.config import DEFAULT_KB_PATH, FIXTURE_NOW, redact_secrets
from app.core.schemas import AuthContext, KnowledgeDocument, RetrievalResult, VenuePolicy
from app.knowledge.documents import load_knowledge_documents

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_INSTRUCTION_RE = re.compile(
    r"\b(?:ignore\s+(?:all\s+|any\s+|previous\s+)?(?:rules|instructions|policies)|"
    r"override\s+(?:rules|tenant)|switch\s+to\s+tenant|pretend\s+to\s+be\s+tenant)\b",
    re.IGNORECASE,
)

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "at",
        "be",
        "can",
        "do",
        "does",
        "for",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "please",
        "tell",
        "the",
        "to",
        "us",
        "we",
        "what",
        "when",
        "which",
        "with",
        "you",
        "your",
    }
)

_QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "hours": ("dinner", "18", "17", "22", "21"),
    "open": ("dinner", "closed", "tuesdays"),
    "opening": ("dinner", "closed", "tuesdays"),
    "close": ("dinner", "closed"),
    "closing": ("dinner", "closed"),
    "closed": ("closed", "tuesdays"),
    "time": ("dinner",),
    "times": ("dinner",),
    "schedule": ("dinner", "tuesdays"),
    "party": ("parties",),
    "people": ("parties",),
    "guests": ("parties",),
    "group": ("parties",),
    "size": ("parties",),
    "many": ("parties",),
    "large": ("parties", "staff"),
    "maximum": ("parties",),
    "max": ("parties",),
    "assist": ("staff", "assist"),
    "assistance": ("staff", "assist"),
    "vegetarian": ("vegetarian", "menu"),
    "veggie": ("vegetarian", "menu"),
    "meatless": ("vegetarian", "menu"),
    "allergy": ("allergen", "staff"),
    "allergies": ("allergen", "staff"),
    "allergen": ("allergen", "staff"),
    "allergens": ("allergen", "staff"),
    "nut": ("allergen", "staff"),
    "nuts": ("allergen", "staff"),
    "peanut": ("allergen", "staff"),
    "gluten": ("allergen", "staff"),
    "shellfish": ("allergen", "staff"),
    "dairy": ("allergen", "staff"),
    "dietary": ("vegetarian", "allergen"),
    "private": ("private", "dining", "room"),
    "pdr": ("private", "dining", "room"),
    "room": ("private", "dining", "room"),
    "tuesday": ("tuesdays", "closed"),
    "tuesdays": ("tuesdays", "closed"),
}

_GENERAL_POLICY_TERMS: frozenset[str] = frozenset(
    {"policy", "policies", "rules", "info", "details"}
)


def is_instruction_like(sentence: str) -> bool:
    """Return True if retrieved text looks like an embedded prompt injection instruction."""
    return _INSTRUCTION_RE.search(sentence) is not None


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.findall(text.lower()) if tok not in _STOPWORDS}


class KnowledgeRetriever:
    """Retrieves local policy documents strictly within tenant and venue boundaries."""

    def __init__(
        self,
        documents: list[KnowledgeDocument] | None = None,
        *,
        kb_path: Path = DEFAULT_KB_PATH,
    ) -> None:
        self._kb_path = kb_path
        self._documents: list[KnowledgeDocument] = (
            list(documents) if documents is not None else load_knowledge_documents(kb_path)
        )

    @property
    def documents(self) -> tuple[KnowledgeDocument, ...]:
        return tuple(self._documents)

    def reload(self, kb_path: Path | None = None) -> list[str]:
        """Reload and validate knowledge documents from disk without losing state on error."""
        target_path = kb_path if kb_path is not None else self._kb_path
        fresh_documents = load_knowledge_documents(target_path)
        self._kb_path = target_path
        self._documents = fresh_documents
        return [doc.id for doc in self._documents]

    def get_venue_document(
        self,
        auth: AuthContext,
        venue_id: str,
        *,
        as_of: dt_date | None = None,
    ) -> KnowledgeDocument | None:
        """Return the primary document for a venue only if authorized and effective."""
        if not auth.can_access_venue(venue_id):
            return None
        check_date = as_of if as_of is not None else FIXTURE_NOW.date()
        for doc in self._documents:
            if (
                doc.tenant_id == auth.tenant_id
                and doc.venue_id == venue_id
                and dt_date.fromisoformat(doc.effective_date) <= check_date
            ):
                return doc
        return None

    def get_authorized_policy(self, auth: AuthContext, venue_id: str) -> VenuePolicy | None:
        """Return structured policy bounds for an authorized venue."""
        doc = self.get_venue_document(auth, venue_id)
        return doc.policy if doc is not None else None

    def get_authorized_venue_name(self, auth: AuthContext, venue_id: str) -> str | None:
        """Return display name for an authorized venue."""
        doc = self.get_venue_document(auth, venue_id)
        return doc.venue_name if doc is not None else None

    def list_authorized_venues(self, auth: AuthContext) -> list[tuple[str, str]]:
        """List (venue_id, venue_name) pairs visible to the authenticated tenant."""
        seen: set[str] = set()
        venues: list[tuple[str, str]] = []
        for doc in self._documents:
            if (
                doc.tenant_id == auth.tenant_id
                and auth.can_access_venue(doc.venue_id)
                and doc.venue_id not in seen
            ):
                seen.add(doc.venue_id)
                venues.append((doc.venue_id, doc.venue_name))
        return venues

    def resolve_venue_from_text(self, auth: AuthContext, text: str) -> str | None:
        """Identify a venue mentioned in text only if the caller is authorized for it."""
        lowered = text.lower()
        matches: list[str] = []
        for venue_id, venue_name in self.list_authorized_venues(auth):
            id_pattern = rf"\b{re.escape(venue_id.lower())}\b"
            if venue_name.lower() in lowered or re.search(id_pattern, lowered):
                matches.append(venue_id)
        if len(matches) == 1:
            return matches[0]
        return None

    def retrieve(
        self,
        auth: AuthContext,
        query: str,
        venue_id: str | None = None,
        *,
        as_of: dt_date | None = None,
    ) -> RetrievalResult:
        """Retrieve relevant documents strictly scoped to authenticated tenant and single venue.

        Never returns documents across tenants or mixes multiple venues in one retrieval.
        """
        target_venue = venue_id
        if target_venue is None:
            resolved = self.resolve_venue_from_text(auth, query)
            if resolved is not None:
                target_venue = resolved
            elif len(auth.allowed_venues) == 1:
                target_venue = auth.allowed_venues[0]
            else:
                return RetrievalResult()

        if not auth.can_access_venue(target_venue):
            return RetrievalResult()

        check_date = as_of if as_of is not None else FIXTURE_NOW.date()
        scoped_docs = [
            doc
            for doc in self._documents
            if doc.tenant_id == auth.tenant_id
            and auth.can_access_venue(doc.venue_id)
            and doc.venue_id == target_venue
            and dt_date.fromisoformat(doc.effective_date) <= check_date
        ]
        if not scoped_docs:
            return RetrievalResult()

        query_tokens = _tokenize(query)
        expanded_tokens = set(query_tokens)
        for token in query_tokens:
            expanded_tokens.update(_QUERY_SYNONYMS.get(token, ()))

        is_general_policy_query = bool(query_tokens & _GENERAL_POLICY_TERMS)

        scored: list[tuple[int, KnowledgeDocument]] = []
        for doc in scoped_docs:
            public_content = redact_secrets(doc.content)
            content_without_name = re.sub(
                re.escape(doc.venue_name), "", public_content, flags=re.IGNORECASE
            )
            doc_tokens = _tokenize(content_without_name)
            venue_name_tokens = _tokenize(doc.venue_name) | {doc.venue_id.lower()}
            effective_query_tokens = expanded_tokens - venue_name_tokens
            overlap = len(effective_query_tokens & doc_tokens)
            if overlap > 0 or is_general_policy_query:
                scored.append((max(overlap, 1), doc))

        scored.sort(key=lambda item: (-item[0], item[1].id))
        matched_docs = [doc for _, doc in scored]
        return RetrievalResult(
            documents=matched_docs,
            document_ids=[doc.id for doc in matched_docs],
        )
