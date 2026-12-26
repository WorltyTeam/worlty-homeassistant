"""Momentary actions for Worlty hubs."""

from homeassistant.components.button import ButtonEntity

from .entity import setup_entry_platform
from .input_entity import WorltyInputEntity


class WorltyFilterResetButton(WorltyInputEntity, ButtonEntity):
    """Reset a filter once without persisting an on or off state."""

    _action = True

    async def async_press(self) -> None:
        """Send one reset request."""
        await self.async_set_value(True)


async def async_setup_entry(hass, entry, async_add_entities):
    """Expose only the explicitly writable filter reset as a button."""
    setup_entry_platform(
        entry,
        async_add_entities,
        platform="button",
        input_factory=WorltyFilterResetButton,
    )
