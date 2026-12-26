"""HA views of individual capabilities in hub input entities."""

from __future__ import annotations

from typing import Any

from homeassistant.const import EntityCategory

from .entity import WorltyEntity
from .input import InputCapability, input_capabilities, input_capability
from .naming import interphone_time_name
from .runtime import WorltyRuntime


class WorltyInputEntity(WorltyEntity):
    """Per-field HA identities that preserve the transport resource ID."""

    _action = False

    def __init__(
        self,
        runtime: WorltyRuntime,
        resource_id: str,
        capability_id: int,
        *,
        mode: int | None = None,
    ) -> None:
        """Bind this input to the domain and ID advertised in the catalog."""
        self.capability_id = capability_id
        super().__init__(
            runtime,
            resource_id,
            capability=capability_id,
            mode=mode,
            domain="button" if self._action else None,
        )
        field = self.field
        self._attr_entity_category = (
            EntityCategory.CONFIG
            if field is not None and field.writable
            else EntityCategory.DIAGNOSTIC
        )

    @property
    def field(self) -> InputCapability | None:
        """Find this entity's input field in the current resource."""
        resource = self.resource
        return (
            input_capability(resource, self.capability_id)
            if resource is not None
            else None
        )

    @property
    def available(self) -> bool:
        """Determine availability from the connection and resource state."""
        return super().available and self._is_current_projection()

    @property
    def value(self) -> Any:
        """Decode the input field's raw state to an HA value."""
        resource, field = self.resource, self.field
        if resource is None or field is None:
            return None
        return field.decode(
            resource.state.get("input", {}).get(str(self.capability_id)),
            self.runtime.hass.config.language,
        )

    def _entity_name(self) -> str:
        """Keep input fields distinct within the shared entity name format."""
        base = super()._entity_name()
        field, resource = self.field, self.resource
        if field is None:
            return base or str(self.capability_id)
        if self.capability_id == 10 and field.platform == "number":
            base = interphone_time_name(resource.metadata, base)
        label = field.label(self.runtime.hass.config.language)
        if (
            base
            and (
                resource.entity_type in (3, 8) or len(input_capabilities(resource)) > 1
            )
            and base != label
        ):
            return f"{base} · {label}"
        return base or label

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return resource identifiers and descriptive state attributes."""
        attributes = {
            **super().extra_state_attributes,
            "worlty_capability_id": self.capability_id,
        }
        field = self.field
        resource = self.resource
        if (
            field is not None
            and field.readable
            and resource is not None
            and resource.entity_type == 3
            and self.capability_id in (33, 72)
        ):
            reported = resource.state.get("input", {}).get(str(self.capability_id))
            if type(reported) is int and reported >= 0:
                attributes["worlty_reported_value"] = reported
        flags = field.flags if field is not None else ()
        if flags:
            attributes["worlty_supported_flags"] = list(flags)
        return attributes

    async def async_set_value(self, value: Any) -> None:
        """Send a write request for the current input field through the runtime."""
        await self.runtime.async_set_input_value(
            self.resource_id, self.capability_id, value
        )
