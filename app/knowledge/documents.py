"""Local JSON knowledge base document loader and venue metadata lookup."""

from __future__ import annotations

import json
from pathlib import Path

from app.core.config import DEFAULT_KB_PATH
from app.core.schemas import KnowledgeDocument


def load_knowledge_documents(kb_path: Path = DEFAULT_KB_PATH) -> list[KnowledgeDocument]:
    """Load and validate synthetic venue policy documents from local JSON."""
    raw_text = kb_path.read_text(encoding="utf-8")
    raw_items = json.loads(raw_text)
    if not isinstance(raw_items, list):
        raise ValueError("Knowledge base JSON must contain a list of documents.")
    return [KnowledgeDocument.model_validate(item) for item in raw_items]
