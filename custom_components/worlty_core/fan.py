"""Worlty fan and ventilation entities."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_DEVICE_ID, CONF_PROTOCOL, DOMAIN, PROTOCOL_V1
from .entity import SupportedOptions, WorltyEntity, setup_entry_platform
from .model import WorltyModelChange, provider_entity_unique_id
from .runtime import invalid_control
from .wdp.generated_external_platform import CAPABILITY_BY_ID

_VENTILATION_MODES = {
    item["value"]: item["key"] for item in CAPABILITY_BY_ID[14]["values"]
}
_FAN_SPEED_NAMES = {
    item["value"]: item["key"] for item in CAPABILITY_BY_ID[15]["values"]
}
# WEAK precedes LOW. AUTO and ECO are presets, not ordered speeds.
_SPEED_LEVELS = (7, 1, 2, 3, 5)
_SPEED_PRESETS = {4: "auto", 6: "eco"}
_LEGACY_PRESETS = ("auto", "eco")
_PRESET_BINDINGS = "ventilation_preset_bindings"


def _preset_alias(name: str, field: str) -> str:
    """Return an explicit preset ID for one ventilation field."""
    return f"{name}_{'mode' if field == 'vm' else 'speed'}"


class WorltyFan(WorltyEntity, FanEntity):
    """Map one fan to its writable modes and speed scale."""

    _attr_translation_key = "hub_ventilation"

    def __init__(
        self, runtime, resource_id: str, legacy_presets: frozenset[str] | None = None
    ) -> None:
        """Retain any preset evidence from before HA refreshes registry capabilities."""
        super().__init__(runtime, resource_id)
        self._legacy_presets = legacy_presets

    _catalog = None
    _restricted = False

    def _refresh(self, *, persist=False):
        """Build speed and preset choices only when the hub or HA binding changes."""
        r = self.resource
        entry = self.registry_entry
        saved = entry.options.get(DOMAIN, {}).get(_PRESET_BINDINGS, {}) if entry else {}
        if not isinstance(saved, Mapping):
            saved = {}
        if not r or (
            self._catalog is r.metadata
            and self._saved == saved
            and (not persist or self._bound)
        ):
            return
        self._bound = persist
        self._saved = dict(saved)
        self._catalog = r.metadata
        self._levels = r.overrides.get("15", {}).get("ev", ())
        self._speeds = tuple(v for v in _SPEED_LEVELS if v in self._levels)
        field = r.overrides.get("58", {})
        self._percentages = ()
        self._restricted = "ev" in field
        maximum, step = field.get("mx", 100), field.get("st", 1)
        if (
            r.writable(58)
            and field.get("vt") == 2
            and field.get("mn", 0) == 0
            and type(maximum) is int
            and type(step) is int
            and 1 <= step <= maximum <= 100
        ):
            grid = range(0, maximum + 1, step)
            self._percentages = tuple(v for v in grid if v in field.get("ev", grid))
        self._positive = tuple(v for v in self._percentages if v)
        self._count = len(self._speeds)
        if self._positive:
            self._count = len(self._positive) if self._restricted else 100 // step
        self._can_speed = not r.writable(1) or r.supports_power(True)
        self._shown = self._available_presets()
        bindings = {}
        self._aliases = {}
        legacy = self._legacy_presets
        for name in _LEGACY_PRESETS:
            mode, speed = name + "_mode", name + "_speed"
            bound = saved.get(name)
            if bound not in ("vm", "speed", "unresolved"):
                if (
                    legacy
                    and name in legacy
                    and ((speed in legacy) != (mode in legacy))
                ):
                    bound = "vm" if speed in legacy else "speed"
                elif (
                    mode in self._shown and speed in self._shown and legacy is not None
                ):
                    bound = "unresolved"
                elif mode in self._shown:
                    bound = "vm"
                elif speed in self._shown:
                    bound = "speed"
                else:
                    continue
            bindings[name] = bound
            key = _preset_alias(name, bound)
            if bound != "unresolved" and key in self._shown:
                self._aliases[key] = self._shown[name] = self._shown.pop(key)
        self._preset_names = {target: name for name, target in self._shown.items()}
        self._selectable = self._shown | self._aliases
        if persist and entry and bindings != saved:
            self._saved = bindings
            self.registry_entry = er.async_get(self.hass).async_update_entity_options(
                self.entity_id,
                DOMAIN,
                {**entry.options.get(DOMAIN, {}), _PRESET_BINDINGS: bindings},
            )

    @property
    def speed_count(self):
        """Describe the current manual slider."""
        self._refresh()
        return self._count if self.resource else 0

    @property
    def is_on(self) -> bool | None:
        """Return the current power state."""
        return self.resource.power if self.resource else None

    @property
    def percentage(self) -> int | None:
        """Keep each displayed speed within its own input interval."""
        resource = self.resource
        if resource is None:
            return None
        if self.is_on is False:
            return 0
        value = resource.state.get("speed")
        self._refresh()
        speeds = self._speeds
        percent = resource.state.get("fan_percentage")
        # A read-only motor percentage can fall outside the slider interval
        # for its own speed. Prefer the writable scale when both are reported.
        if (
            resource.overrides.get("58", {}).get("ac", 0) & 1
            and type(percent) is int
            and 0 <= percent <= 100
            and (self._positive or not resource.writable(15) or value not in speeds)
        ):
            return percent
        if value == 0:
            return 0
        if value not in speeds:
            return None
        return 100 * (speeds.index(value) + 1) // len(speeds)

    def _available_presets(self) -> dict[str, tuple[str, int]]:
        """Collect explicit writable presets without ambiguous aliases."""
        resource = self.resource
        if resource is None:
            return {}
        presets = {}
        if resource.writable(14) and resource.writable(1):
            for value in resource.overrides["14"].get("ev", []):
                name = _VENTILATION_MODES.get(value)
                if name is not None and resource.supports_power(value != 0):
                    key = _preset_alias(name, "vm") if name in _LEGACY_PRESETS else name
                    presets[key] = ("vm", value)
        if resource.writable(15) and self._can_speed:
            for value in self._levels:
                if (name := _SPEED_PRESETS.get(value)) is not None:
                    presets[_preset_alias(name, "speed")] = ("speed", value)
        return presets

    async def async_added_to_hass(self) -> None:
        """Persist the original meaning of each legacy automation choice."""
        self._refresh(persist=True)
        await super().async_added_to_hass()

    def _handle_model_change(self, change: WorltyModelChange) -> None:
        """Remember new option IDs only on metadata changes."""
        if (
            self.resource_id in change.all_ids
            and self.resource
            and self.resource.metadata is not self._catalog
        ):
            self._refresh(persist=True)
        super()._handle_model_change(change)

    @property
    def preset_mode(self) -> str | None:
        """Report the active preset using its bound or explicit option ID."""
        resource = self.resource
        if resource is None:
            return None
        self._refresh()
        if self.is_on is False:
            return "off" if "off" in self._shown else None
        mode, speed = resource.state.get("vm"), resource.state.get("speed")
        if mode in (None, 1) and speed in _SPEED_PRESETS:
            return self._preset_names.get(
                ("speed", speed), _preset_alias(_SPEED_PRESETS[speed], "speed")
            )
        name = _VENTILATION_MODES.get(mode)
        if name in _LEGACY_PRESETS:
            name = _preset_alias(name, "vm")
        return self._preset_names.get(("vm", mode), name)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Keep independently observed mode and speed accessible together."""
        attributes = super().extra_state_attributes
        resource = self.resource
        if resource is not None:
            for field, capability, names, attribute in (
                ("vm", "14", _VENTILATION_MODES, "worlty_ventilation_mode"),
                ("speed", "15", _FAN_SPEED_NAMES, "worlty_fan_speed"),
            ):
                value = resource.state.get(field)
                if (
                    resource.overrides.get(capability, {}).get("ac", 0) & 1
                    and value in names
                ):
                    attributes[attribute] = names[value]
        return attributes

    @property
    def preset_modes(self) -> list[str] | None:
        """Expose only selectable presets."""
        self._refresh()
        if self.resource and self._shown:
            return SupportedOptions(list(self._shown), set(self._aliases))
        return None

    @property
    def supported_features(self) -> FanEntityFeature:
        """Expose controls supported by the current descriptors."""
        features = FanEntityFeature(0)
        resource = self.resource
        if resource is None:
            return features
        self._refresh()
        if self._can_speed and (
            self._positive or resource.writable(15) and self._speeds
        ):
            features |= FanEntityFeature.SET_SPEED
        if self._shown:
            features |= FanEntityFeature.PRESET_MODE
        if resource.supports_power(True):
            features |= FanEntityFeature.TURN_ON
        if resource.supports_power(False):
            features |= FanEntityFeature.TURN_OFF
        return features

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Send only the requested settings and permitted power command."""
        if percentage == 0 or preset_mode == "off":
            await self.async_turn_off()
            return
        self._refresh()
        resource = self.resource
        if resource is None:
            raise invalid_control()
        state = {"v": True} if resource.writable(1) else {}
        if percentage is not None:
            if type(percentage) not in (int, float) or not 0 < percentage <= 100:
                raise invalid_control()
            if self._positive and type(percentage) is int:
                state["fan_percentage"] = next(
                    (v for v in self._positive if v >= percentage), self._positive[-1]
                )
            elif not self._positive and self._speeds and resource.writable(15):
                state["speed"] = self._speeds[
                    math.ceil(percentage * len(self._speeds) / 100) - 1
                ]
            else:
                raise invalid_control()
        if preset_mode is not None:
            preset = self._selectable.get(preset_mode)
            if not preset:
                raise invalid_control()
            field, value = preset
            if field == "speed" and percentage is not None:
                raise invalid_control("hub_fan_conflict")
            state[field] = value
        await self.runtime.async_set_state(self.resource_id, state)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Prefer power over an explicitly supported zero speed."""
        self._refresh()
        if self.resource is None:
            raise invalid_control()
        if self.resource.writable(1):
            state = {"v": False}
        elif 0 in self._percentages:
            state = {"fan_percentage": 0}
        elif self.resource.writable(15) and 0 in self._levels:
            state = {"speed": 0}
        else:
            raise invalid_control()
        await self.runtime.async_set_state(self.resource_id, state)

    async def async_set_percentage(self, percentage: int) -> None:
        """Request a speed using the same rules as turn-on."""
        await self.async_turn_on(percentage=percentage)

    async def async_increase_speed(self, percentage_step: int | None = None) -> None:
        """Advance by one allowed percentage unless an explicit step was supplied."""
        self._refresh()
        speeds = self._positive if self.resource and self._restricted else ()
        if percentage_step is not None or not speeds:
            await super().async_increase_speed(percentage_step)
            return
        current = self.percentage or 0
        if higher := next((value for value in speeds if value > current), None):
            await self.async_set_percentage(higher)

    async def async_decrease_speed(self, percentage_step: int | None = None) -> None:
        """Use the preceding allowed speed and only turn off when permitted."""
        self._refresh()
        speeds = self._positive if self.resource and self._restricted else ()
        if percentage_step is not None or not speeds:
            await super().async_decrease_speed(percentage_step)
            return
        current = self.percentage
        if not current:
            return
        lower = next((value for value in reversed(speeds) if value < current), 0)
        await self.async_set_percentage(lower)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Use the same preset mapping as turn-on."""
        await self.async_turn_on(preset_mode=preset_mode)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up entities for the configured device protocol."""
    if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
        from .v1.fan import async_setup_entry as setup_v1

        await setup_v1(hass, entry, async_add_entities)
        return

    def build_fan(runtime, resource_id):
        # Read the old registry entry before HA writes the new option list.
        registry = er.async_get(hass)
        unique_id = provider_entity_unique_id(
            pad_id=str(entry.data[CONF_DEVICE_ID]), resource_id=resource_id
        )
        entity_id = registry.async_get_entity_id("fan", DOMAIN, unique_id)
        previous = registry.async_get(entity_id) if entity_id is not None else None
        legacy_presets = None
        if previous is not None:
            options = (previous.capabilities or {}).get("preset_modes") or ()
            legacy_presets = frozenset(options)
        return WorltyFan(runtime, resource_id, legacy_presets)

    setup_entry_platform(
        entry,
        async_add_entities,
        platform="fan",
        factory=build_fan,
    )
