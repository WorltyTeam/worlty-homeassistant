"""Worlty cover entities."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import WorltyEntity, setup_entry_platform
from .runtime import invalid_control


class WorltyCover(WorltyEntity, CoverEntity):
    """Worlty hub cover with normalized positions."""

    @property
    def current_cover_position(self) -> int | None:
        """Return the current cover position as a percentage."""
        resource = self.resource
        value = resource.state.get("pos") if resource is not None else None
        return (
            max(0, min(100, round(value))) if isinstance(value, (int, float)) else None
        )

    @property
    def is_closed(self) -> bool | None:
        """Determine whether the cover is closed from its position."""
        position = self.current_cover_position
        return position == 0 if position is not None else None

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Return the HA features supported by this resource."""
        resource = self.resource
        features = CoverEntityFeature(0)
        if resource and resource.writable(16):
            features |= CoverEntityFeature.SET_POSITION
            if self._supports_position(100):
                features |= CoverEntityFeature.OPEN
            if self._supports_position(0):
                features |= CoverEntityFeature.CLOSE
        for action, feature in (
            (1, CoverEntityFeature.OPEN),
            (2, CoverEntityFeature.CLOSE),
            (3, CoverEntityFeature.STOP),
        ):
            if self._supports_action(action):
                features |= feature
        return features

    def _supports_position(self, position: int) -> bool:
        """Check the position against the same descriptor validation as a write."""
        descriptor = self.resource.overrides.get("16", {}) if self.resource else {}
        minimum, maximum = descriptor.get("mn", 0), descriptor.get("mx", 100)
        step = descriptor.get("st", 1)
        return bool(
            descriptor.get("ac", 0) & 2
            and minimum <= position <= maximum
            and step > 0
            and math.isclose(
                (position - minimum) / step,
                round((position - minimum) / step),
                abs_tol=1e-6,
            )
        )

    async def _send_action(self, action: int, position: int | None = None) -> None:
        if self._supports_action(action):
            state = {"cover_action": action}
        elif position is not None and self._supports_position(position):
            state = {"pos": position}
        else:
            raise invalid_control()
        await self.runtime.async_set_state(self.resource_id, state)

    def _supports_action(self, action: int) -> bool:
        """Check whether the cover supports the requested dedicated action."""
        resource = self.resource
        return resource is not None and action in resource.options(57)

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Send the open action or the fully open position."""
        await self._send_action(1, 100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Send the close action or the fully closed position."""
        await self._send_action(2, 0)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Send the dedicated stop action."""
        await self._send_action(3)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Clamp the requested position to an integer from 0 to 100 and send it."""
        position = max(0, min(100, round(kwargs[ATTR_POSITION])))
        await self.runtime.async_set_state(self.resource_id, {"pos": position})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up entities for the configured device protocol."""
    setup_entry_platform(
        entry,
        async_add_entities,
        platform="cover",
        factory=WorltyCover,
    )
