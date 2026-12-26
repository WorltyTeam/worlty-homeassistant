"""Worlty local time inputs and classic pad time support."""

from homeassistant.components.time import TimeEntity

from .const import CONF_PROTOCOL, PROTOCOL_V1
from .entity import setup_entry_platform
from .input_entity import WorltyInputEntity


class WorltyInputTime(WorltyInputEntity, TimeEntity):
    """Time input exposed as an HA time entity."""

    @property
    def native_value(self):
        """Return the current value in its HA native type."""
        return self.value


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up entities for the configured device protocol."""
    if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
        from .v1.time import async_setup_entry as setup_v1

        await setup_v1(hass, entry, async_add_entities)
        return
    setup_entry_platform(
        entry, async_add_entities, platform="time", input_factory=WorltyInputTime
    )
