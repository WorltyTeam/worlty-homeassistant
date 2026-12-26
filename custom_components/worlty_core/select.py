"""Worlty enumeration inputs."""

from homeassistant.components.select import SelectEntity

from .entity import SupportedOptions, setup_entry_platform
from .input import interphone_modes
from .input_entity import WorltyInputEntity


class WorltyInputSelect(WorltyInputEntity, SelectEntity):
    """Enumeration input exposed as an HA select entity."""

    def __init__(self, runtime, resource_id, capability_id):
        """Preserve existing selections while preferring switches for new entries."""
        super().__init__(runtime, resource_id, capability_id)
        if capability_id == 26 and interphone_modes(self.resource):
            self._attr_entity_registry_enabled_default = False

    @property
    def options(self):
        """Return selectable labels in the current language."""
        field = self.field
        if field is None:
            return []
        language = self.runtime.hass.config.language
        aliases = field.option_aliases(language)
        visible = [label for label in field.options(language) if label in aliases]
        return SupportedOptions(visible, set(aliases))

    @property
    def current_option(self):
        """Return the selected value."""
        return self.value

    @property
    def extra_state_attributes(self):
        """Expose the hub's stable enum value for language-independent conditions."""
        attributes = super().extra_state_attributes
        field, resource = self.field, self.resource
        if field is not None and field.readable and resource is not None:
            reported = resource.state.get("input", {}).get(str(self.capability_id))
            if type(reported) is int:
                attributes["worlty_reported_value"] = reported
        return attributes

    async def async_select_option(self, option):
        """Forward the selected option as an input field write request."""
        await self.async_set_value(option)


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up entities for the configured device protocol."""
    setup_entry_platform(
        entry, async_add_entities, platform="select", input_factory=WorltyInputSelect
    )
