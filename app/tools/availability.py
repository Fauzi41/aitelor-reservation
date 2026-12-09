"""Synthetic availability fixture tool."""

from __future__ import annotations

from app.core.config import FIXTURE_BOOKING_DATE
from app.core.schemas import AvailabilityResult, FindAvailabilityArgs
from app.storage.repository import StateRepository

_AVAILABLE_SLOT = ("A1", FIXTURE_BOOKING_DATE, "19:00", 2)
_AVAILABLE_SLOT_ID = "slot-1"


class AvailabilityTool:
    """Returns exact assignment fixture availability without fabricating extra slots."""

    def __init__(self, repository: StateRepository) -> None:
        self._repository = repository

    def find_availability(
        self,
        args: FindAvailabilityArgs,
        *,
        tenant_id: str | None = None,
    ) -> AvailabilityResult:
        self._repository.record_tool_call("findAvailability", tenant_id=tenant_id)
        key = (args.venue_id, args.date, args.time, args.party_size)
        if key == _AVAILABLE_SLOT:
            return AvailabilityResult(status="available", slot_id=_AVAILABLE_SLOT_ID)
        return AvailabilityResult(status="unavailable")
