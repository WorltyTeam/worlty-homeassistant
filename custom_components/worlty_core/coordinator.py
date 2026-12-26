"""Ownership of active hub sessions and existing internal storage in HA."""

from __future__ import annotations

import asyncio
import secrets
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    CONF_DEVICE_ID,
    CONF_HA_INSTANCE_ID,
    DOMAIN,
    EXTERNAL_PLATFORM_ID_HOME_ASSISTANT,
)
from .core_state import CoreStateError, restore_stored_state
from .errors import WorltyAuthenticationError
from .session import PadSession

if TYPE_CHECKING:
    from .runtime import WorltyRuntime

DATA_COORDINATOR = "coordinator"
_STORE_VERSION = 1
_STORE_KEY = f"{DOMAIN}.coordinator"


class WorltyCoreCoordinator:
    """Manage runtimes and storage without exposing inactive contracts."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize hub runtimes, sessions, and shared storage."""
        self._runtimes_by_pad: dict[str, WorltyRuntime] = {}
        self._load_lock = asyncio.Lock()
        self._store: Store[dict[str, Any]] = Store(
            hass,
            _STORE_VERSION,
            _STORE_KEY,
            private=True,
        )
        self._loaded = False

    async def async_load(self) -> None:
        """Validate existing shared storage once."""
        async with self._load_lock:
            if not self._loaded:
                restore_stored_state(await self._store.async_load())
                self._loaded = True

    def register_runtime(self, runtime: WorltyRuntime) -> None:
        """Reject duplicate runtimes and bind the hub session."""
        data = runtime.entry.data
        pad, principal = data[CONF_DEVICE_ID], data[CONF_HA_INSTANCE_ID]
        platform = EXTERNAL_PLATFORM_ID_HOME_ASSISTANT
        if not all(isinstance(v, str) and v for v in (pad, principal)) or platform <= 0:
            raise WorltyAuthenticationError("PAD session identity is invalid")
        existing = self._runtimes_by_pad.get(pad)
        if existing is not None and existing is not runtime:
            raise CoreStateError("PAD_ALREADY_LOADED")
        if runtime.pad_session is not None:
            bound = runtime.pad_session
            if (
                existing is not runtime
                or runtime.coordinator is not self
                or bound.pad_id != pad
                or bound.platform_id != platform
                or not secrets.compare_digest(
                    bound.platform_instance_id.encode(), principal.encode()
                )
            ):
                raise WorltyAuthenticationError(
                    "PAD session is already bound to another external platform"
                )
            return
        self._runtimes_by_pad[pad] = runtime
        runtime.pad_session = PadSession(pad, platform, principal)
        runtime.coordinator = self

    def unregister_runtime(self, runtime: WorltyRuntime) -> None:
        """Only the active owner may release its original binding."""
        session = runtime.pad_session
        if session and self._runtimes_by_pad.get(session.pad_id) is runtime:
            del self._runtimes_by_pad[session.pad_id]
            runtime.pad_session = runtime.coordinator = None


async def async_get_coordinator(hass: HomeAssistant) -> WorltyCoreCoordinator:
    """Reuse the coordinator or initialize it after validating stored state."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    coordinator = domain_data.get(DATA_COORDINATOR)
    if not isinstance(coordinator, WorltyCoreCoordinator):
        coordinator = domain_data[DATA_COORDINATOR] = WorltyCoreCoordinator(hass)
    await coordinator.async_load()
    return coordinator
