"""Shared behavior for Worlty Core entities."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo, Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .display_name import (
    contentful_name,
    default_name_with_suffix,
    localized_display_name,
)
from .model import (
    WorltyModelChange,
    WorltyResource,
    provider_entity_unique_id,
)
from .naming import device_display_name, hub_entity_name
from .runtime import WorltyRuntime
from .wdp import LOCALIZATION_REGISTRY

_ENTITY_CLASS_LABELS = {
    (int(item["entityType"]), int(item["entityClass"])): item["labels"]
    for item in LOCALIZATION_REGISTRY.get("entityClasses", ())
}
_ENTITY_TYPE_LABELS = {
    int(item["entityType"]): item["labels"]
    for item in LOCALIZATION_REGISTRY.get("entityTypes", ())
}
_LOCALIZED_KEYS = {
    str(item["key"]): item["labels"]
    for item in LOCALIZATION_REGISTRY.get("entries", ())
}


class SupportedOptions(list[str]):
    """Show current choices while accepting aliases in HA service validation."""

    def __init__(self, visible: list[str], aliases: set[str]) -> None:
        """Keep compatibility aliases out of the displayed list."""
        super().__init__(visible)
        self._aliases = aliases

    def __contains__(self, option: object) -> bool:
        """Accept a visible choice or a supported service alias."""
        return super().__contains__(option) or (
            isinstance(option, str) and option in self._aliases
        )


class WorltyEntity(Entity):
    """Base class for one Worlty hub Device API entity."""

    _attr_should_poll = False

    def __init__(
        self,
        runtime: WorltyRuntime,
        resource_id: str,
        *,
        capability: int | None = None,
        mode: int | None = None,
        domain: str | None = None,
    ):
        """Keep the registration that created this entity for future catalog checks."""
        self.runtime = runtime
        self.resource_id = resource_id
        resource = self.resource
        if not domain and resource:
            domain = next(
                (p for p, c, m in resource.projections if (c, m) == (capability, mode)),
                None,
            )
        self._registration = (domain, capability, mode)
        self._attr_unique_id = provider_entity_unique_id(
            pad_id=str(runtime.entry.data["device_id"]),
            resource_id=resource_id,
            capability_id=capability,
            mode=mode,
            action=domain == "button",
        )
        self._remove_listener: Callable[[], None] | None = None

    @property
    def resource(self) -> WorltyResource | None:
        """Return this entity's resource from the current model."""
        return self.runtime.model.entities.get(self.resource_id)

    @property
    def available(self) -> bool:
        """Determine availability from the connection and resource state."""
        resource = self.resource
        return (
            self.runtime.presenting
            and resource is not None
            and self.runtime.model.resource_available(resource)
        )

    @property
    def has_entity_name(self) -> bool:
        """Use HA device context for main controls and shortened feature labels."""
        complete = self._complete_name()
        if complete is None:
            return True
        if contentful_name(self.resource.metadata.get("name")):
            return False
        domain, cap, mode = self._registration
        if cap is not None and domain != "valve" and mode is None:
            return False
        return self.name != complete

    def _complete_name(self) -> str | None:
        """Prefer the derived firmware name, then a contentful legacy alias."""
        resource = self.resource
        if resource is None:
            return None
        return localized_display_name(
            resource.metadata.get("display_names"), self.runtime.hass.config.language
        ) or contentful_name(resource.metadata.get("name"))

    @property
    def name(self) -> str | None:
        """Return the default name part without changing HA's registry override."""
        label = self._entity_name()
        r = self.resource
        domain, capability, _ = self._registration
        if not r or capability is not None and domain != "valve":
            return label
        model = self.runtime.model
        device = model.devices.get(r.device_id)
        part = hub_entity_name(
            r, device, domain, label, self.runtime.hass.config.language
        )
        if part is None and any(
            peer != self.resource_id
            and model.entities[peer].entity_type == r.entity_type
            and model.entities[peer].entity_class == r.entity_class
            for peer in model.children.get(r.device_id, ())
        ):
            return label
        return part

    def _entity_name(self) -> str:
        """Resolve the entity alias or translated name with its literal suffix."""
        resource = self.resource
        if resource is None:
            return self.resource_id
        name = self._complete_name()
        if name is not None:
            return name
        locale = self.runtime.hass.config.language
        label = None
        for labels in (
            _LOCALIZED_KEYS.get(str(resource.metadata.get("name_key", "")), {}),
            _ENTITY_CLASS_LABELS.get((resource.entity_type, resource.entity_class), {}),
            _ENTITY_TYPE_LABELS.get(resource.entity_type, {}),
        ):
            label = labels.get(locale) or labels.get("en")
            if label:
                break
        name = str(label or self.resource_id)
        return default_name_with_suffix(name, resource.metadata.get("name_suffix"))

    def _device_name(self, device_id: str) -> str:
        """Resolve the device alias or translated name with its literal suffix."""
        return device_display_name(
            self.runtime.model.devices.get(device_id, {}),
            device_id,
            self.runtime.hass.config.language,
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return HA device identifiers and the parent hub relationship."""
        resource = self.resource
        device_id = resource.device_id if resource is not None else self.resource_id
        metadata = self.runtime.model.devices.get(device_id, {})
        source = (
            metadata.get("source") if isinstance(metadata.get("source"), dict) else {}
        )
        pad_id = str(self.runtime.entry.data["device_id"])
        identifiers = {(DOMAIN, f"{pad_id}:{device_id}")}
        name = self._device_name(device_id)
        device_registry = dr.async_get(self.runtime.hass)
        parent = device_registry.async_get_device_by_identifier(
            (DOMAIN, pad_id), self.runtime.entry.entry_id
        )
        return DeviceInfo(
            identifiers=identifiers,
            name=name,
            manufacturer=str(source.get("manufacturer") or "Worlty"),
            model=str(source.get("model") or "월티 허브"),
            **({"via_device_id": parent.id} if parent is not None else {}),
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return resource identifiers and descriptive state attributes."""
        resource = self.resource
        if resource is None:
            return {"worlty_resource_id": self.resource_id}
        return {
            "worlty_resource_id": self.resource_id,
            "worlty_revision": resource.revision,
            "worlty_capabilities": list(resource.capabilities),
        }

    async def async_added_to_hass(self) -> None:
        """Subscribe to model changes and clean up resources removed during setup."""
        await super().async_added_to_hass()
        self._remove_listener = self.runtime.add_model_listener(
            self._handle_model_change
        )
        # Resources may be removed, hidden, or retyped while platform registration
        # waits.
        if not self._is_current_projection():
            self.hass.async_create_task(
                self._async_remove_completely(), f"{DOMAIN}-remove-{self.resource_id}"
            )

    def _is_current_projection(self) -> bool:
        """Check that the resource remains visible on this entity's platform."""
        return (
            self.resource is not None
            and self._registration in self.resource.projections
        )

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from model changes before removing the entity."""
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        await super().async_will_remove_from_hass()

    def _handle_model_change(self, change: WorltyModelChange) -> None:
        """Refresh current metadata or remove an obsolete projection."""
        if self.resource_id not in change.all_ids:
            return
        if not self._is_current_projection():
            self.hass.async_create_task(
                self._async_remove_completely(),
                f"{DOMAIN}-remove-{self.resource_id}",
            )
            return
        # HA sets this during registration; metadata can later change name mode.
        entry = getattr(self, "registry_entry", None)
        if entry is not None and entry.has_entity_name != self.has_entity_name:
            self.registry_entry = er.async_get(self.hass).async_update_entity(
                self.entity_id, has_entity_name=self.has_entity_name
            )
        self.async_write_ha_state()

    async def _async_remove_completely(self) -> None:
        """Remove an obsolete entity from both the platform and registry."""
        await asyncio.sleep(0)
        # Keep a resource restored before its scheduled removal runs.
        if self._is_current_projection():
            return
        if self.entity_id and er.async_get(self.hass).async_get(self.entity_id):
            er.async_get(self.hass).async_remove(self.entity_id)
        await self.async_remove(force_remove=True)


def setup_entry_platform(
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    *,
    platform: str,
    factory: Callable | None = None,
    input_factory: Callable | None = None,
    mode_factory: Callable | None = None,
) -> None:
    """Track additions once per domain. Existing entity listeners handle removals."""
    runtime = entry.runtime_data
    known = {}

    def update(ids):
        additions = []
        for ident in sorted(ids):
            resource = runtime.model.entities.get(ident)
            old = known.pop(ident, ())
            if not resource:
                continue
            for registration in resource.projections:
                domain, cap, mode = registration
                if domain != platform:
                    continue
                known.setdefault(ident, set()).add(registration)
                if registration in old:
                    continue
                if mode is not None:
                    additions.append(mode_factory(runtime, ident, mode))
                elif cap is not None and input_factory:
                    additions.append(input_factory(runtime, ident, cap))
                else:
                    additions.append(factory(runtime, ident))
        if additions:
            async_add_entities(additions)

    update(runtime.model.entities)
    entry.async_on_unload(
        runtime.add_model_listener(
            lambda change: update(change.catalog) if change.catalog else None
        )
    )
