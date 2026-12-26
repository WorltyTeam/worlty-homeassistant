"""Hub inputs driven by descriptors rather than names or provider policy."""

from __future__ import annotations

import math
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .wdp.generated_external_platform import (
    CAPABILITY_BY_ID,
    LOCALIZATION_REGISTRY,
    MEASUREMENT_UNITS,
)

_CAPABILITY_LABELS = {
    item["capabilityId"]: item["labels"]
    for item in LOCALIZATION_REGISTRY.get("capabilities", ())
}
_ENUM_LABELS = {
    item["enumDomainId"]: {value["value"]: value["labels"] for value in item["values"]}
    for item in LOCALIZATION_REGISTRY.get("enumDomains", ())
}
_EPOCH_DATE = date(1970, 1, 1)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_UNITS = {item["id"]: item["wire"] for item in MEASUREMENT_UNITS}


def _number(value: Any) -> bool:
    """Check for a finite descriptor number without accepting booleans."""
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True, slots=True)
class InputCapability:
    """View of the current descriptor without a separate configuration store."""

    capability_id: int
    descriptor: dict[str, Any]

    @property
    def defaults(self) -> dict[str, Any]:
        """Return the capability's default WDP descriptor."""
        return CAPABILITY_BY_ID.get(self.capability_id, {})

    @property
    def value_type(self) -> int:
        """Return the value type declared by the descriptor."""
        return self.descriptor.get("vt", 0)

    @property
    def readable(self) -> bool:
        """Check whether the descriptor permits reads."""
        return self.capability_id != 50 and bool(self.descriptor.get("ac", 0) & 1)

    @property
    def writable(self) -> bool:
        """Check whether the descriptor permits writes."""
        return bool(self.descriptor.get("ac", 0) & 2)

    @property
    def platform(self) -> str | None:
        """Select an HA platform from the value type and access permissions."""
        if self.writable:
            return {
                1: "switch",
                2: "number",
                3: "select",
                4: "time",
                5: "date",
                6: "datetime",
                7: "number",
                9: "text",
            }.get(self.value_type)
        if self.readable:
            return (
                "binary_sensor"
                if self.value_type == 1
                else ("sensor" if self.value_type in range(2, 10) else None)
            )
        return None

    def label(self, language: str) -> str:
        """Return the capability label in the requested language."""
        labels = _CAPABILITY_LABELS.get(self.capability_id, {})
        return (
            labels.get(language)
            or labels.get("en")
            or str(self.defaults.get("key", self.capability_id))
        )

    def _definition(self, key: str, default_key: str, fallback: Any = None) -> Any:
        """Prefer an explicit descriptor field over its default definition."""
        return self.descriptor.get(key, self.defaults.get(default_key, fallback))

    @property
    def flags(self) -> tuple[int, ...]:
        """Return flags declared by the descriptor or default definition."""
        values = self.descriptor.get("fv")
        if values is None:
            values = [item["value"] for item in self.defaults.get("values", ())]
        return tuple(value for value in values if type(value) is int and value > 0)

    @property
    def minimum(self) -> float:
        """Return the minimum from the descriptor or default definition."""
        return self._definition(
            "mn",
            "minimum",
            0 if self.value_type in (4, 5, 6, 7) else -sys.float_info.max,
        )

    @property
    def flag_mask(self) -> int:
        """Combine the declared flags into an allowed bit mask."""
        mask = 0
        for flag in self.flags:
            mask |= flag
        return mask

    @property
    def maximum(self) -> float:
        """Return the maximum allowed by the descriptor and flag limits."""
        if self.value_type == 7 and self.has_flag_limits:
            return min(
                self._definition("mx", "maximum", self.flag_mask), self.flag_mask
            )
        fallback = {4: 86399, 5: 2932896, 6: 8640000000000000, 7: 4294967295}.get(
            self.value_type, sys.float_info.max
        )
        return self._definition("mx", "maximum", fallback)

    @property
    def step(self) -> float:
        """Return a valid adjustment step."""
        step = self._definition("st", "step")
        if _number(step) and step > 0:
            return step
        precision = self._definition("pr", "precision", 0)
        return 10**-precision if type(precision) is int and 0 <= precision <= 12 else 1

    @property
    def max_length(self) -> int:
        """Return the maximum length capped by the capability default."""
        return min(
            self._definition("ml", "maxLength", 256),
            self.defaults.get("maxLength", 256),
        )

    @property
    def unit(self) -> str | None:
        """Return the unit from the descriptor or default definition."""
        return (
            self._definition("un", "unit", _UNITS.get(self.defaults.get("unitId")))
            or None
        )

    @property
    def has_flag_limits(self) -> bool:
        """Check whether an allowed flag list is defined."""
        return "fv" in self.descriptor or "values" in self.defaults

    def options(self, language: str) -> dict[str, int]:
        """Return selectable values and their labels."""
        values = self.descriptor.get("ev")
        defaults = {
            item["value"]: item["key"] for item in self.defaults.get("values", ())
        }
        if values is None:
            values = list(defaults)
        default_domain = 28 if self.capability_id == 33 else None
        labels = _ENUM_LABELS.get(self.descriptor.get("ed", default_domain), {})
        labeled = []
        for value in values:
            localized = labels.get(value, {})
            if self.capability_id == 72 and not localized:
                labeled.append((str(value), value))
                continue
            label = (
                localized.get(language)
                or localized.get("en")
                or defaults.get(value)
                or str(value)
            )
            labeled.append((label, value))
        counts = Counter(label for label, _ in labeled)
        return {
            f"{label} ({value})" if counts[label] > 1 else label: value
            for label, value in labeled
        }

    def option_aliases(self, language: str) -> dict[str, int]:
        """Accept existing option labels in either supported HA language."""
        values: dict[str, set[int]] = {}
        for locale in dict.fromkeys((language, "en", "ko")):
            for label, value in self.options(locale).items():
                values.setdefault(label, set()).add(value)
        return {
            label: wires.pop() for label, wires in values.items() if len(wires) == 1
        }

    def decode(self, value: Any, language: str) -> Any:
        """Convert a readable raw value to its HA input type."""
        if not self.readable:
            return None
        vt = self.value_type
        if vt == 1:
            return (
                bool(value) if type(value) in (int, bool) and value in (0, 1) else None
            )
        if vt == 9:
            return value if isinstance(value, str) else None
        if not _number(value):
            return None
        if vt == 2:
            if self.capability_id == 32 and (
                type(value) is not int or not 0 <= value <= self.maximum
            ):
                return None
            return value
        if type(value) is not int:
            return None
        if vt == 3:
            return next(
                (
                    label
                    for label, wire in self.options(language).items()
                    if wire == value
                ),
                None,
            )
        try:
            if vt == 4:
                return (
                    time(value // 3600, value % 3600 // 60, value % 60)
                    if 0 <= value < 86400
                    else None
                )
            if vt == 5:
                return _EPOCH_DATE + timedelta(days=value) if value >= 0 else None
            if vt == 6:
                return _EPOCH + timedelta(milliseconds=value) if value >= 0 else None
            if vt == 7:
                return (
                    value
                    if value >= 0
                    and (not self.has_flag_limits or value & ~self.flag_mask == 0)
                    else None
                )
            if vt == 8:
                return value
        except (OverflowError, ValueError):
            return None
        return None

    def encode(self, value: Any, language: str) -> int | float | str:
        """Validate an HA native value against the current writable descriptor."""
        if not self.writable or self.platform is None:
            raise ValueError("Capability is not writable")
        vt = self.value_type
        if vt == 1:
            choices = self.descriptor.get("ev")
            if (
                type(value) is not bool
                or self.capability_id == 50
                and not value
                or choices is not None
                and int(value) not in choices
            ):
                raise ValueError("Invalid boolean or momentary action")
            return int(value)
        if vt == 3:
            options = self.option_aliases(language)
            if not isinstance(value, str) or value not in options:
                raise ValueError("Unsupported selection")
            return options[value]
        if vt == 9:
            if not isinstance(value, str) or len(value) > self.max_length:
                raise ValueError("Invalid text length")
            value.encode("utf-8")
            return value
        if vt == 4:
            if (
                not isinstance(value, time)
                or value.tzinfo is not None
                or value.microsecond
            ):
                raise ValueError("Time must be local whole seconds")
            value = value.hour * 3600 + value.minute * 60 + value.second
        elif vt == 5:
            if type(value) is not date:
                raise ValueError("Date required")
            value = (value - _EPOCH_DATE).days
        elif vt == 6:
            if not isinstance(value, datetime) or value.utcoffset() is None:
                raise ValueError("Timezone-aware datetime required")
            if value.microsecond % 1000:
                raise ValueError("Whole milliseconds required")
            elapsed = value.astimezone(UTC) - _EPOCH
            value = (
                elapsed.days * 86400000
                + elapsed.seconds * 1000
                + elapsed.microseconds // 1000
            )
        if not _number(value) or not self.minimum <= value <= self.maximum:
            raise ValueError("Value is outside the declared range")
        if (vt in (4, 5, 6, 7) or self.capability_id == 32) and int(value) != value:
            raise ValueError("Integer value required")
        if vt == 7 and self.has_flag_limits and int(value) & ~self.flag_mask:
            raise ValueError("Unsupported flag bits")
        step = self._definition("st", "step")
        if _number(step) and step > 0:
            origin = self._definition("mn", "minimum", 0)
            try:
                if (Decimal(str(value)) - Decimal(str(origin))) % Decimal(str(step)):
                    raise ValueError("Value does not match the declared step")
            except InvalidOperation as err:
                raise ValueError("Invalid numeric precision") from err
        return int(value) if vt in (4, 5, 6, 7) or self.capability_id == 32 else value


def _input_capability(
    capability_id: int, descriptor: dict[str, Any]
) -> InputCapability | None:
    """Build one supported field using the same descriptor validation everywhere."""
    if (
        type(descriptor.get("vt")) is not int
        or type(descriptor.get("ac")) is not int
        or descriptor["ac"] not in (1, 2, 3)
    ):
        return None
    field = InputCapability(capability_id, descriptor)
    return field if field.platform is not None else None


def valid_light_aux_descriptor(capability_id: str, descriptor: dict[str, Any]) -> bool:
    """Validate raw declarations before malformed fields can become controls."""
    if capability_id not in ("32", "33", "72"):
        return True
    access = descriptor.get("ac")
    value_type = descriptor.get("vt")
    if (
        type(access) is not int
        or access not in (1, 2, 3)
        or type(value_type) is not int
    ):
        return False
    if capability_id == "32":
        minimum = descriptor.get("mn", 0)
        maximum = descriptor.get("mx")
        step = descriptor.get("st", 1)
        return (
            value_type == 2
            and "un" not in descriptor
            and type(minimum) is int
            and type(maximum) is int
            and type(step) is int
            and 0 <= minimum <= maximum <= 2**53 - 1
            and maximum > 0
            and 0 < step <= 2**53 - 1
        )

    if value_type != 3:
        return False
    if capability_id == "72":
        if access == 2 or descriptor.keys() - {"vt", "ac", "ev"}:
            return False
        allowed = {option["value"] for option in CAPABILITY_BY_ID[72]["values"]}
    else:
        # Capability 33 has exactly one WDP enum domain. An omitted ed uses it.
        if type(descriptor.get("ed", 28)) is not int or descriptor.get("ed", 28) != 28:
            return False
        allowed = _ENUM_LABELS[28]
    values = descriptor.get("ev")
    return (
        isinstance(values, list)
        and 0 < len(values) <= len(allowed)
        and all(type(value) is int and value in allowed for value in values)
        and len(set(values)) == len(values)
    )


def input_capability(resource: Any, capability_id: int) -> InputCapability | None:
    """Find a supported field for an Input or a light's auxiliary controls."""
    if capability_id == 73 or capability_id not in resource.capabilities:
        return None
    key = str(capability_id)
    descriptor = resource.overrides.get(key, {})
    field = _input_capability(capability_id, descriptor)
    if resource.entity_type == 7:
        if capability_id == 50 and (
            resource.entity_class != 11
            or field is None
            or field.value_type != 1
            or not field.writable
            or 1 not in descriptor.get("ev", (1,))
        ):
            return None
        return field
    if resource.entity_type == 8 and resource.entity_class == 1:
        return (
            field
            if capability_id == 13 and field is not None and field.value_type == 1
            else None
        )
    if resource.entity_type != 3 or field is None:
        return None
    if key in ("32", "33", "72"):
        return field if valid_light_aux_descriptor(key, descriptor) else None
    if (
        capability_id == 54
        and field.value_type == 2
        and not field.writable
        and field.unit == "K"
    ):
        return field
    return None


def input_capabilities(resource: Any) -> dict[int, InputCapability]:
    """Expose supported descriptor fields without inventing controls."""
    if resource.entity_type not in (3, 7, 8):
        return {}
    return {
        capability_id: field
        for capability_id in resource.capabilities
        if (field := input_capability(resource, capability_id)) is not None
    }


def interphone_modes(resource: Any) -> tuple[int, ...]:
    """Return explicitly supported interphone modes with a writable default."""
    if resource is None or resource.entity_type != 7 or resource.entity_class != 7:
        return ()
    field = input_capability(resource, 26)
    if (
        field is None
        or field.value_type != 3
        or field.descriptor.get("ac") != 3
        or field.descriptor.get("ed") != 33
    ):
        return ()
    values = field.descriptor.get("ev")
    if (
        not isinstance(values, list)
        or any(type(value) is not int or value not in (0, 1, 2, 3) for value in values)
        or len(values) != len(set(values))
        or 0 not in values
    ):
        return ()
    return tuple(mode for mode in (1, 2, 3) if mode in values)
