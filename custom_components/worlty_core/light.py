"""Worlty light entities."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_PROTOCOL, PROTOCOL_V1
from .entity import WorltyEntity, setup_entry_platform
from .runtime import invalid_control


class WorltyLight(WorltyEntity, LightEntity):
    """Hub light with percentage or device-specific brightness levels."""

    def _levels(self, *, write: bool) -> range | tuple[int, ...]:
        """Return the ordered positive levels permitted by both grid and choices."""
        resource = self.resource
        if resource is None or 31 not in resource.capabilities:
            return ()
        descriptor = resource.overrides.get("31", {})
        if not descriptor.get("ac", 0) & (2 if write else 1):
            return ()
        return (
            resource.levels
            if resource.levels is not None
            else resource.light_levels(descriptor)
        )

    def _percentage(self, brightness: int) -> int | float | None:
        """Round a positive HA brightness to a declared percentage, including fractional steps."""
        resource = self.resource
        if resource is None or not resource.writable(2):
            return None
        descriptor = resource.overrides.get("2", {})
        minimum = descriptor.get("mn", 0)
        maximum = descriptor.get("mx", 100)
        step = descriptor.get("st", 1)
        if (
            descriptor.get("vt", 2) != 2
            or any(
                type(value) not in (int, float) or not math.isfinite(value)
                for value in (minimum, maximum, step)
            )
            or not 0 <= minimum <= maximum <= 100
            or step <= 0
        ):
            return None
        first = minimum or step
        if first > maximum or not math.isfinite(100 / step):
            return None
        raw = brightness * 100 / 255
        requested = max(1, round(raw))
        if "ev" in descriptor:
            permitted = sorted(
                v
                for v in descriptor["ev"]
                if first <= v <= maximum
                and math.isclose(
                    (v - minimum) / step,
                    round((v - minimum) / step),
                    rel_tol=0,
                    abs_tol=1e-6,
                )
            )
            if not permitted:
                return None
            return next((v for v in permitted if v >= requested), permitted[-1])
        # Round-trip the 8-bit representation of an observed fractional grid point.
        nearest = first + round((raw - first) / step) * step
        if first <= nearest <= maximum and round(nearest * 255 / 100) == brightness:
            value = nearest
        else:
            last = math.floor((maximum - first) / step + 1e-9)
            index = max(0, min(last, math.ceil((requested - first) / step - 1e-9)))
            value = first + index * step
        value = round(value, 12)
        if not 0 < value <= maximum:
            return None
        return int(value) if value == int(value) else value

    @property
    def is_on(self) -> bool | None:
        """Return the current power state."""
        return self.resource.power if self.resource else None

    @property
    def brightness(self) -> int | None:
        """Convert device brightness to the HA brightness range."""
        resource = self.resource
        if resource is None:
            return None
        percent = resource.state.get("br")
        if (
            resource.overrides.get("2", {}).get("ac", 0) & 1
            and type(percent) in (int, float)
            and 0 <= percent <= 100
        ):
            return round(percent * 255 / 100)
        levels = self._levels(write=False)
        level = resource.state.get("br_level")
        if not levels or type(level) not in (int, float) or not math.isfinite(level):
            return None
        if level == 0:
            return 0
        if int(level) != level or int(level) not in levels:
            return None
        ordinal = levels.index(int(level)) + 1
        if len(levels) <= 100:
            percent = ordinal * 100 // len(levels)
            return round(percent * 255 / 100)
        return max(1, ordinal * 255 // len(levels))

    def _kelvin_bounds(self) -> tuple[int, int] | None:
        """Expose native color temperature only with a declared Kelvin range."""
        resource = self.resource
        if resource is None or not resource.writable(54):
            return None
        field = resource.overrides.get("54", {})
        minimum, maximum = field.get("mn"), field.get("mx")
        if (
            field.get("vt") == 2
            and field.get("un", "K") == "K"
            and type(minimum) is int
            and type(maximum) is int
            and 0 < minimum <= maximum
        ):
            return minimum, maximum
        return None

    @property
    def color_temp_kelvin(self) -> int | None:
        """Show the last actual Kelvin observation, if readable."""
        resource = self.resource
        if resource is not None and resource.overrides.get("54", {}).get("ac", 0) & 1:
            value = resource.state.get("color_temperature")
            if type(value) is int and value > 0:
                return value
        return None

    @property
    def min_color_temp_kelvin(self) -> int:
        """Use the fixture's advertised warm limit."""
        bounds = self._kelvin_bounds()
        return bounds[0] if bounds else super().min_color_temp_kelvin

    @property
    def max_color_temp_kelvin(self) -> int:
        """Use the fixture's advertised cool limit."""
        bounds = self._kelvin_bounds()
        return bounds[1] if bounds else super().max_color_temp_kelvin

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """Return native Kelvin or brightness controls when supported."""
        if self._kelvin_bounds() is not None:
            return {ColorMode.COLOR_TEMP}
        resource = self.resource
        if (
            resource is not None
            and resource.supports_power(True)
            and (self._percentage(255) is not None or self._levels(write=True))
        ):
            return {ColorMode.BRIGHTNESS}
        return {ColorMode.ONOFF}

    @property
    def color_mode(self) -> ColorMode:
        """Return the HA color mode supported by the resource."""
        return next(iter(self.supported_color_modes))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send a request to turn on the resource."""
        state: dict[str, Any] = {"v": True}
        if ATTR_BRIGHTNESS in kwargs:
            brightness = max(0, min(255, int(kwargs[ATTR_BRIGHTNESS])))
            if brightness == 0:
                await self.async_turn_off()
                return
            if (percentage := self._percentage(brightness)) is not None:
                state["br"] = percentage
            elif levels := self._levels(write=True):
                count = len(levels)
                if count <= 100:
                    percent = max(1, round(brightness * 100 / 255))
                    index = (percent * count - 1) // 100
                else:
                    index = (brightness * count - 1) // 255
                state["br_level"] = levels[index]
            else:
                raise invalid_control()
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = kwargs[ATTR_COLOR_TEMP_KELVIN]
            bounds = self._kelvin_bounds()
            if (
                bounds is None
                or type(kelvin) is not int
                or not bounds[0] <= kelvin <= bounds[1]
            ):
                raise invalid_control()
            if ATTR_BRIGHTNESS not in kwargs:
                state = {}
            state["color_temperature"] = kelvin
        await self.runtime.async_set_state(self.resource_id, state)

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
        from .v1.light import async_setup_entry as setup_v1

        await setup_v1(hass, entry, async_add_entities)
        return

    setup_entry_platform(
        entry,
        async_add_entities,
        platform="light",
        factory=WorltyLight,
    )
