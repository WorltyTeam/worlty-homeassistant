"""Worlty climate entities."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    PRESET_AWAY,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_PROTOCOL, DOMAIN, PROTOCOL_V1
from .entity import WorltyEntity, setup_entry_platform
from .wdp.generated_external_platform import CAPABILITY_BY_ID

_HVAC_MODES = {
    0: HVACMode.OFF,
    1: HVACMode.HEAT,
    2: HVACMode.COOL,
    3: HVACMode.AUTO,
    4: HVACMode.DRY,
    5: HVACMode.FAN_ONLY,
}
_HVAC_MODE_IDS = {value: key for key, value in _HVAC_MODES.items()}
_HVAC_ACTIONS = {
    0: HVACAction.OFF,
    1: HVACAction.HEATING,
    2: HVACAction.COOLING,
    4: HVACAction.DRYING,
    5: HVACAction.FAN,
    10: HVACAction.IDLE,
}
_FAN_MODES = {
    0: "off",
    1: "on",
    2: "auto",
    3: "low",
    4: "medium",
    5: "high",
    6: "focus",
    7: "diffuse",
    8: "natural",
    9: "weak",
    10: "turbo",
}
_FAN_MODE_IDS = {value: key for key, value in _FAN_MODES.items()}
_SWING_MODES = {item["value"]: item["key"] for item in CAPABILITY_BY_ID[30]["values"]}
_SWING_MODE_IDS = {value: key for key, value in _SWING_MODES.items()}


class WorltyClimate(WorltyEntity, ClimateEntity):
    """Worlty hub climate entity mapping WDP mode IDs to HA modes."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    @property
    def native_current_temperature(self) -> float | None:
        """Return the observed temperature."""
        resource = self.resource
        value = resource.state.get("ct") if resource is not None else None
        return float(value) if isinstance(value, (int, float)) else None

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        resource = self.resource
        value = resource.state.get("tt") if resource is not None else None
        return float(value) if isinstance(value, (int, float)) else None

    # Older HA versions read the legacy names instead of the native API.
    if not hasattr(ClimateEntity, "native_temperature_unit"):
        _attr_temperature_unit = _attr_native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Map power and operating state to an HA HVAC mode."""
        resource = self.resource
        if resource is None:
            return None
        if resource.state.get("v") is False:
            return HVACMode.OFF
        value = resource.state.get("m")
        if value == 6 and self._supports_away_mode:
            return HVACMode.HEAT
        return _HVAC_MODES.get(int(value)) if isinstance(value, int) else None

    @property
    def _supports_away_mode(self) -> bool:
        """Check whether the device declares the away operating mode."""
        resource = self.resource
        return bool(
            resource
            and resource.entity_class == 1
            and {1, 6}.issubset(resource.options(5, write=False))
        )

    @property
    def preset_mode(self) -> str | None:
        """Return the current preset mode."""
        if not self._supports_away_mode:
            return None
        value = self.resource.state.get("m")
        if type(value) is not int:
            return None
        return PRESET_AWAY if value == 6 else PRESET_NONE if value == 1 else None

    @property
    def preset_modes(self) -> list[str] | None:
        """Return the presets supported by this resource."""
        resource = self.resource
        if (
            self._supports_away_mode
            and resource.supports_power(True)
            and resource.writable(5)
        ):
            return [PRESET_NONE, PRESET_AWAY]
        return None

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Return the HVAC modes supported by this resource."""
        resource = self.resource
        if resource is None:
            return []
        modes = [HVACMode.OFF] if resource.supports_power(False) else []
        if resource.supports_power(True):
            modes.extend(
                _HVAC_MODES[value]
                for value in dict.fromkeys(resource.options(5))
                if value in _HVAC_MODES and value != 0
            )
        return modes

    @property
    def hvac_action(self) -> HVACAction | None:
        """Map the operating state to an HA HVAC action."""
        resource = self.resource
        if resource is None:
            return None
        value = resource.state.get("a")
        if resource.entity_class == 1:
            mode = resource.state.get("m")
            if type(value) is int and value in (0, 1, 10):
                if mode == 6 and value == 1:
                    return None
                return _HVAC_ACTIONS[value]
            if mode == 6:
                return None
        if resource.state.get("v") is False:
            return HVACAction.OFF
        return _HVAC_ACTIONS.get(int(value)) if isinstance(value, int) else None

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        resource = self.resource
        value = resource.state.get("f") if resource is not None else None
        return _FAN_MODES.get(int(value)) if isinstance(value, int) else None

    @property
    def fan_modes(self) -> list[str] | None:
        """Return the fan modes supported by this resource."""
        resource = self.resource
        if not resource or not resource.writable(6):
            return None
        values = resource.options(6)
        if "ev" not in resource.overrides["6"]:
            current = resource.state.get("f")
            values = [current] if type(current) is int else []
        return [
            _FAN_MODES[value]
            for value in values
            if value in _FAN_MODES and resource.supports_power(value != 0)
        ] or None

    @property
    def swing_mode(self) -> str | None:
        """Return the current swing mode."""
        resource = self.resource
        value = resource.state.get("swing") if resource is not None else None
        return _SWING_MODES.get(value) if type(value) is int else None

    @property
    def swing_modes(self) -> list[str] | None:
        """Return the swing modes supported by this resource."""
        resource = self.resource
        if not resource or not resource.supports_power(True):
            return None
        return [
            _SWING_MODES[v]
            for v in resource.options(30)
            if type(v) is int and v in _SWING_MODES
        ] or None

    @property
    def min_temp(self) -> float:
        """Return the minimum target temperature."""
        resource = self.resource
        value = resource.overrides.get("3", {}).get("mn") if resource else None
        return float(value) if isinstance(value, (int, float)) else 5.0

    @property
    def max_temp(self) -> float:
        """Return the maximum target temperature."""
        resource = self.resource
        value = resource.overrides.get("3", {}).get("mx") if resource else None
        return float(value) if isinstance(value, (int, float)) else 35.0

    @property
    def target_temperature_step(self) -> float:
        """Return the target temperature step."""
        resource = self.resource
        value = resource.overrides.get("3", {}).get("st") if resource else None
        return float(value) if isinstance(value, (int, float)) else 1.0

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Return the HA features supported by this resource."""
        resource = self.resource
        if resource is None:
            return ClimateEntityFeature(0)
        features = ClimateEntityFeature(0)
        if resource.supports_power(False):
            features |= ClimateEntityFeature.TURN_OFF
        if resource.supports_power(True):
            features |= ClimateEntityFeature.TURN_ON
            if resource.writable(3):
                features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self.fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
        if self.swing_modes:
            features |= ClimateEntityFeature.SWING_MODE
        if self.preset_modes:
            features |= ClimateEntityFeature.PRESET_MODE
        return features

    async def async_turn_on(self) -> None:
        """Send a request to turn on the resource."""
        await self.runtime.async_set_state(self.resource_id, {"v": True})

    async def async_turn_off(self) -> None:
        """Send a request to turn off the resource."""
        await self.runtime.async_set_state(self.resource_id, {"v": False})

    async def _async_set_option(self, key, option, choices, ids):
        """Only HVAC and fan mode zero turn power off. Swing zero stops oscillation."""
        if not choices or option not in choices:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="hub_invalid_control"
            )
        value = ids[option]
        if value == 0 and key in ("m", "f"):
            await self.async_turn_off()
        else:
            await self.runtime.async_set_state(
                self.resource_id, {"v": True, key: value}
            )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Apply a supported operating mode."""
        await self._async_set_option("m", hvac_mode, self.hvac_modes, _HVAC_MODE_IDS)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Send the requested target temperature."""
        if ATTR_TEMPERATURE not in kwargs:
            return
        mode = kwargs.get(ATTR_HVAC_MODE)
        if mode == HVACMode.OFF:
            await self.async_turn_off()
            return
        if mode == HVACMode.FAN_ONLY or (
            mode is None
            and self.resource is not None
            and self.resource.state.get("v") is not False
            and self.resource.state.get("m") == 5
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="fan_only_temperature"
            )
        state = {"v": True, "tt": float(kwargs[ATTR_TEMPERATURE])}
        if mode is not None:
            mode_id = _HVAC_MODE_IDS.get(mode)
            if mode_id is None or mode not in self.hvac_modes:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="hub_invalid_control"
                )
            state["m"] = mode_id
        await self.runtime.async_set_state(self.resource_id, state)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Apply the selected fan mode."""
        await self._async_set_option("f", fan_mode, self.fan_modes, _FAN_MODE_IDS)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Apply the selected swing mode."""
        await self._async_set_option(
            "swing", swing_mode, self.swing_modes, _SWING_MODE_IDS
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Apply or clear the away preset."""
        await self._async_set_option(
            "m", preset_mode, self.preset_modes, {PRESET_AWAY: 6, PRESET_NONE: 1}
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up entities for the configured device protocol."""
    if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
        from .v1.climate import async_setup_entry as setup_v1

        await setup_v1(hass, entry, async_add_entities)
        return

    setup_entry_platform(
        entry,
        async_add_entities,
        platform="climate",
        factory=WorltyClimate,
    )
