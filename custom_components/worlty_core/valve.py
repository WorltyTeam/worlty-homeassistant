"""Close-only gas valves exposed by Worlty hubs."""

from homeassistant.components.valve import (
    ValveDeviceClass,
    ValveEntity,
    ValveEntityFeature,
)
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .entity import WorltyEntity, setup_entry_platform


class WorltyGasValve(WorltyEntity, ValveEntity):
    """Show the reported opening state and expose only the close action."""

    _attr_device_class = ValveDeviceClass.GAS
    _attr_reports_position = False

    def __init__(self, runtime, resource_id):
        """Keep the valve distinct from the original switch."""
        super().__init__(runtime, resource_id, capability=1, domain="valve")

    @property
    def is_closed(self):
        """Return the observed state without inferring closure from missing data."""
        resource = self.resource
        power = resource.state.get("v") if resource else None
        return not power if isinstance(power, bool) else None

    @property
    def supported_features(self):
        """Allow closure when the hub declares writable power."""
        resource = self.resource
        if resource and resource.supports_power(False):
            return ValveEntityFeature.CLOSE
        return ValveEntityFeature(0)

    async def async_close_valve(self, **kwargs):
        """Close the gas valve."""
        if not self._is_current_projection():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="hub_target_unavailable"
            )
        await self.runtime.async_set_state(self.resource_id, {"v": False})


async def async_setup_entry(hass, entry, async_add_entities):
    """Track gas valves as the hub catalog changes."""
    setup_entry_platform(
        entry, async_add_entities, platform="valve", factory=WorltyGasValve
    )
