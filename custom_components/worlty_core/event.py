"""Worlty event entities."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import WorltyEntity, setup_entry_platform
from .model import WorltyModelChange, event_values


class WorltyEvent(WorltyEntity, EventEntity):
    """Hub state updates exposed as triggered events."""

    _attr_event_types = ["triggered"]

    def _handle_model_change(self, change: WorltyModelChange) -> None:
        """Emit only an actual event value from the active source."""
        resource = self.resource
        if (
            self.resource_id in change.events
            and resource is not None
            and self.runtime.connected
            and self.runtime.model.resource_available(resource)
            and self.runtime._control_source_available(resource)
        ):
            value = resource.state.get("v")
            if type(value) is int and value in event_values(resource):
                self._trigger_event("triggered", {"value": value})
        super()._handle_model_change(change)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up entities for the configured device protocol."""
    setup_entry_platform(
        entry,
        async_add_entities,
        platform="event",
        factory=WorltyEvent,
    )
