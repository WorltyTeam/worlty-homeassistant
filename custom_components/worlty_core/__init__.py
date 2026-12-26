"""Local push integration for classic pads and Worlty hubs."""

from __future__ import annotations

import logging
import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HassJob, HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import (
    CONF_DEVICE_ID,
    CONF_PROTOCOL,
    CONF_TLS_HOSTNAME,
    CONF_TLS_TARGET_ID,
    DOMAIN,
    HUB_REAUTH_RELOAD_ENTRY,
    PLATFORMS,
    PROTOCOL_V1,
    PROTOCOL_V2,
)
from .coordinator import async_get_coordinator
from .errors import WorltyAuthenticationError, WorltyConnectionError
from .naming import configured_pad_name, parent_device_name
from .runtime import WorltyRuntime

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, _config: dict) -> bool:
    """Validate existing shared storage and initialize the integration."""
    await async_get_coordinator(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start the device protocol without sharing authentication state."""
    if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
        from .v1 import async_setup_entry as setup_v1

        return await setup_v1(hass, entry)

    coordinator = await async_get_coordinator(hass)
    runtime = WorltyRuntime(hass, entry)
    entry.runtime_data = runtime
    coordinator.register_runtime(runtime)
    setup_complete = False
    forwarding = False
    address = tuple(
        entry.data.get(key) for key in (CONF_HOST, CONF_PORT, CONF_TLS_HOSTNAME)
    )
    try:
        await runtime.async_start()
        pad_id = str(entry.data[CONF_DEVICE_ID])
        pad_name = configured_pad_name(
            entry.data,
            title=entry.title,
            pad_id=pad_id,
        )
        target_id = entry.data.get(CONF_TLS_TARGET_ID)
        connections = (
            {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(target_id))}
            if isinstance(target_id, str) and re.fullmatch(r"[0-9A-F]{12}", target_id)
            else set()
        )
        dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, pad_id)},
            connections=connections,
            manufacturer="Worlty",
            model="월티 허브",
            name=parent_device_name(pad_name, pad_id),
        )
        forwarding = True
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        setup_complete = True
    except WorltyAuthenticationError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="hub_authentication_failed"
        ) from err
    except (WorltyConnectionError, OSError, TimeoutError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="hub_connection_failed"
        ) from err
    finally:
        if not setup_complete:
            try:
                try:
                    if forwarding:
                        try:
                            await hass.config_entries.async_unload_platforms(
                                entry, PLATFORMS
                            )
                        except (HomeAssistantError, OSError):
                            _LOGGER.warning(
                                "Could not unload partially configured hub platforms"
                            )
                finally:
                    await runtime.async_stop()
            finally:
                _remove_runtime_registration(hass, entry)

    applied_config = (entry.data, entry.options)

    async def reload_if_config_changed(
        hass: HomeAssistant, updated_entry: ConfigEntry
    ) -> None:
        """Reload for connection or options changes, not discovery bookkeeping."""
        if (
            HUB_REAUTH_RELOAD_ENTRY.get() != updated_entry.entry_id
            and (updated_entry.data, updated_entry.options) != applied_config
        ):
            await hass.config_entries.async_reload(updated_entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(reload_if_config_changed))
    entry.async_on_unload(hass.async_add_shutdown_job(HassJob(runtime.async_stop)))
    if address != tuple(
        entry.data.get(key) for key in (CONF_HOST, CONF_PORT, CONF_TLS_HOSTNAME)
    ):
        # The regular update listener was not present while startup awaited I/O.
        # HA's reload task waits for this setup to release the entry lock.
        hass.config_entries.async_schedule_reload(entry.entry_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload entity platforms before closing their shared transport."""
    if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
        from .v1 import async_unload_entry as unload_v1

        return await unload_v1(hass, entry)

    runtime: WorltyRuntime = entry.runtime_data
    # HA does not run on_unload callbacks when unloading fails.
    # Keep runtime and registration ownership until retry or shutdown completes cleanup.
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await runtime.async_stop()
    _remove_runtime_registration(hass, entry)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Mark the hub protocol while preserving existing trust data and IDs."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        if entry.data.get(CONF_PROTOCOL, PROTOCOL_V2) != PROTOCOL_V2:
            return False
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PROTOCOL: PROTOCOL_V2}, version=2
        )
    return True


def _remove_runtime_registration(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Release only the registration of a fully cleaned-up runtime."""
    domain_data = hass.data.get(DOMAIN)
    coordinator = (
        domain_data.get("coordinator") if isinstance(domain_data, dict) else None
    )
    runtime = getattr(entry, "runtime_data", None)
    if isinstance(runtime, WorltyRuntime) and coordinator is not None:
        coordinator.unregister_runtime(runtime)
    entry.runtime_data = None
