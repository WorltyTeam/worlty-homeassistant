"""Worlty switch entities."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_PROTOCOL, DOMAIN, PROTOCOL_V1
from .entity import WorltyEntity, setup_entry_platform
from .input import interphone_modes
from .input_entity import WorltyInputEntity


class WorltyInterphoneModeSwitch(WorltyInputEntity, SwitchEntity):
    """Expose one mode while retaining the original transport resource."""

    def __init__(self, runtime: Any, resource_id: str, mode: int) -> None:
        """Give each supported mode an independent HA registry identity."""
        super().__init__(runtime, resource_id, 26, mode=mode)
        self.mode = mode

    @property
    def is_on(self) -> bool | None:
        """Derive all switches from the shared confirmed mode state."""
        resource, field = self.resource, self.field
        if (
            resource is None
            or field is None
            or self.mode not in interphone_modes(resource)
        ):
            return None
        value = resource.state.get("input", {}).get("26")
        supported = field.descriptor.get("ev", ())
        if type(value) is not int or value not in supported:
            return None
        return value == self.mode

    def _entity_name(self) -> str:
        """Keep the source entity name and add the mode's functional label."""
        labels = (
            {1: "열기예약", 2: "자동열기", 3: "거절"}
            if self.runtime.hass.config.language == "ko"
            else {1: "Open once", 2: "Auto open", 3: "Reject"}
        )
        base = super()._entity_name()
        if (
            self.resource
            and not self.resource.metadata.get("name")
            and base
            in (
                "세대현관 모드",
                "공동현관 모드",
                "Home entrance mode",
                "Building entrance mode",
            )
        ):
            return f"{base.rsplit(' ', 1)[0]} {labels[self.mode]}"
        return f"{base} · {labels[self.mode]}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Include the selected mode along with the original resource identifiers."""
        return {**super().extra_state_attributes, "worlty_interphone_mode": self.mode}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Select this mode through the existing confirmed write path."""
        await self.runtime.async_set_interphone_mode(self.resource_id, self.mode, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear this mode only if the device still has it selected."""
        await self.runtime.async_set_interphone_mode(self.resource_id, self.mode, False)


class WorltyInputSwitch(WorltyInputEntity, SwitchEntity):
    """Writable boolean input capability."""

    def __init__(self, runtime, resource_id: str, capability_id: int) -> None:
        """Keep existing filter reset automation IDs and prefer the button."""
        super().__init__(runtime, resource_id, capability_id)
        if capability_id == 50:
            self._attr_entity_registry_visible_default = False

    @property
    def is_on(self) -> bool | None:
        """Return the current power state."""
        return self.value

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send a request to turn on the resource."""
        await self.async_set_value(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send a request to turn off the resource."""
        await self.async_set_value(False)


class WorltySwitch(WorltyEntity, SwitchEntity):
    """Binary actuator exposed by a Worlty hub."""

    def __init__(self, runtime, resource_id: str) -> None:
        """Keep legacy gas switch IDs available for existing automations."""
        super().__init__(runtime, resource_id)
        if self.resource is not None and self.resource.is_gas_valve:
            self._attr_entity_registry_visible_default = False

    @property
    def is_on(self) -> bool | None:
        """Return the current power state."""
        return self.resource.power if self.resource else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send a request to turn on the resource."""
        if self.resource is not None and self.resource.is_gas_valve:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="gas_close_only"
            )
        await self.runtime.async_set_state(self.resource_id, {"v": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send a request to turn off the resource."""
        await self.runtime.async_set_state(self.resource_id, {"v": False})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up entities for the configured device protocol."""
    if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
        from .v1.switch import async_setup_entry as setup_v1

        await setup_v1(hass, entry, async_add_entities)
        return

    setup_entry_platform(
        entry,
        async_add_entities,
        platform="switch",
        factory=WorltySwitch,
        input_factory=WorltyInputSwitch,
        mode_factory=WorltyInterphoneModeSwitch,
    )
