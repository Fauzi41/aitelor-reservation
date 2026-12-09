"""Runtime configuration, fixture constants, and safe logging helpers."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_KB_PATH = PROJECT_ROOT / "data" / "knowledge_base.json"
DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "runtime_state.json"

FIXTURE_BOOKING_DATE = "2026-11-27"
FIXTURE_TIMEZONE = "Asia/Singapore"


def _load_fixture_tz() -> tzinfo:
    try:
        return ZoneInfo(FIXTURE_TIMEZONE)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=8), name=FIXTURE_TIMEZONE)


FIXTURE_TZ: tzinfo = _load_fixture_tz()
FIXTURE_NOW = datetime(2026, 11, 27, 12, 0, tzinfo=FIXTURE_TZ)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"synthetic-example-only", re.IGNORECASE),
    re.compile(r"\btoken-[A-Za-z0-9_-]+\b"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
)

_SECRET_SENTENCE_PATTERN = re.compile(
    r"[^.?!]*(?:staff\s+pin|private\s+staff|synthetic-example-only|\bpin\b|\bpassword\b|\bsecrets?\b)[^.?!]*[.?!]?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AppConfig:
    """Application settings resolved from environment variables."""

    app_env: str = "local"
    log_level: str = "INFO"
    kb_path: Path = DEFAULT_KB_PATH
    state_path: Path | None = None

    @classmethod
    def from_env(cls) -> AppConfig:
        raw_state_path = os.getenv("APP_STATE_PATH")
        if not raw_state_path or raw_state_path.strip() == "":
            state_path: Path | None = None
        else:
            candidate = Path(raw_state_path.strip())
            state_path = candidate if candidate.is_absolute() else PROJECT_ROOT / candidate

        raw_kb_path = os.getenv("APP_KB_PATH")
        if raw_kb_path:
            kb_candidate = Path(raw_kb_path)
            kb_path = kb_candidate if kb_candidate.is_absolute() else PROJECT_ROOT / kb_candidate
        else:
            kb_path = DEFAULT_KB_PATH

        return cls(
            app_env=os.getenv("APP_ENV", "local"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            kb_path=kb_path,
            state_path=state_path,
        )


def hash_session_ref(session_id: str) -> str:
    """Return a short non-reversible hash of session_id for PII-safe trace logs."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:8]


def contains_secret(text: str) -> bool:
    """Return True when text matches any known secret or token pattern."""
    return any(pattern.search(text) is not None for pattern in _SECRET_PATTERNS)


def redact_secrets(text: str) -> str:
    """Remove secret sentences and redact sensitive token patterns from text."""
    cleaned = _SECRET_SENTENCE_PATTERN.sub("", text)
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure standard structured application logger without exposing secrets."""
    logger = logging.getLogger("aitelor_reservation")
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    return logger
