"""Per-hub Home Assistant session bindings."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PadSession:
    """Active binding of one hub to an authenticated external platform."""

    pad_id: str
    platform_id: int
    platform_instance_id: str
