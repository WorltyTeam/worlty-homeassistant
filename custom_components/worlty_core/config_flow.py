"""Configuration flows for local Worlty device connections."""

from __future__ import annotations

import asyncio
import errno
import logging
import re
import ssl
from dataclasses import dataclass, replace
from ipaddress import IPv4Address, ip_address
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from aiohttp import (
    ClientConnectionError,
    ClientConnectorError,
    ClientSSLError,
    ServerFingerprintMismatch,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_HOST, CONF_PORT
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    AUTH_SCOPES,
    CONF_AUTH_SCOPES,
    CONF_BINDING_GENERATION,
    CONF_CLIENT_ID,
    CONF_DEVICE_ID,
    CONF_HA_INSTANCE_ID,
    CONF_PAD_NAME,
    CONF_PROTOCOL,
    CONF_TLS_HOSTNAME,
    CONF_TLS_SPKI_SHA256,
    CONF_TLS_TARGET_ID,
    CONF_V1_MODE,
    DEFAULT_PORT,
    DOMAIN,
    HUB_REAUTH_RELOAD_ENTRY,
    PROTOCOL_V1,
    PROTOCOL_V2,
    V1_MODE_ADVANCED,
    V1_MODE_BASIC,
)
from .errors import (
    WorltyApprovalUnconfirmedError,
    WorltyAuthenticationError,
    WorltyClientIdentityUnavailableError,
    WorltyConnectionError,
    WorltyIdentityMismatchError,
    WorltyPinMismatchError,
    WorltyRegistrationUnavailableError,
    WorltyRequestError,
)
from .identity import async_get_client_identity
from .naming import config_entry_title, default_pad_name
from .protocol import (
    WorltyLocalClient,
    async_pair_device,
    async_probe_device,
    async_read_hub_certificate,
    valid_binding_generation,
)
from .tls import hub_tls_name, normalize_tls_hostname

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

_LOGGER = logging.getLogger(__name__)

_DISCOVERY_PROFILE = (
    ("model", "pad-v2"),
    ("pv", "1"),
    ("transport", "wss"),
)
_DISCOVERY_IPV4_RESET_DELAYS = (1, 2)
_HUB_SERVICES = ("_worlty-pair._tcp.local.", "_worlty._tcp.local.")
_MANUAL_HUB_ADDRESS = "manual_address"
_CONNECTION_DETAILS = "connection_details"
_REAUTH_TRUST_KEYS = (
    CONF_PROTOCOL,
    CONF_DEVICE_ID,
    CONF_TLS_TARGET_ID,
    CONF_TLS_SPKI_SHA256,
    CONF_CLIENT_ID,
    CONF_HA_INSTANCE_ID,
    CONF_BINDING_GENERATION,
    CONF_HOST,
    CONF_PORT,
    CONF_TLS_HOSTNAME,
)
_V1_ADDRESS_TRUST_KEYS = (
    CONF_PROTOCOL,
    CONF_HOST,
    CONF_PORT,
    CONF_ACCESS_TOKEN,
    CONF_DEVICE_ID,
    "mac_address",
)


@dataclass(frozen=True)
class _HubCandidate:
    """Cached connection hint to validate when selected."""

    host: str
    port: int
    tls_hostname: str
    name: str
    target_id: str = ""
    fallback_endpoint: tuple[str, int] | None = None


async def _ignore_message(message: dict[str, Any]) -> None:
    """Discard messages while probing an authenticated session."""
    return None


def _txt_value(properties: dict[str, Any], key: str) -> str:
    """Normalize a discovery TXT property to text."""
    value = properties.get(key, properties.get(key.encode(), ""))
    return value.decode(errors="ignore") if isinstance(value, bytes) else str(value)


def _hardware_id(value: str) -> str:
    """Normalize an advertised MAC; TXT is a hint, not authentication."""
    value = value.replace(":", "").replace("-", "").upper()
    return value if re.fullmatch(r"[0-9A-F]{12}", value) else ""


def _dhcp_hub_id(info: DhcpServiceInfo) -> str:
    """Match a hub DHCP hostname against its MAC suffix before any probe."""
    mac = _hardware_id(info.macaddress)
    if mac and info.hostname.lower().rstrip(".") in {
        hub_tls_name(mac),
        hub_tls_name(mac).removesuffix(".local"),
    }:
        return mac
    return ""


def _hub_profile_matches(properties: dict[str, Any]) -> bool:
    """Identify hub service records by their advertised protocol profile."""
    return all(
        _txt_value(properties, key).strip().lower() == expected
        for key, expected in _DISCOVERY_PROFILE
    )


def _display_name(value: str, fallback: str) -> str:
    """Use a normalized device name or the supplied fallback."""
    name = "".join(character for character in value if character.isprintable()).strip()
    return name[:128] or fallback


def _discovery_name(info: ZeroconfServiceInfo, fallback: str) -> str:
    """Read the display name advertised by the discovered device."""
    advertised = _txt_value(info.properties, "name")
    suffix = f".{info.type}"
    if not advertised and info.name.lower().endswith(suffix.lower()):
        advertised = info.name[: -len(suffix)]
    return _display_name(advertised, fallback)


def _discovery_ipv4_connection_reset(host: str, error: BaseException) -> bool:
    """Recognize an IPv4 transport reset through the probe's exception chain."""
    try:
        IPv4Address(host)
    except ValueError:
        return False

    reason: BaseException | None = error
    transport_error = False
    reset: bool | None = None
    seen: set[int] = set()
    while reason is not None and id(reason) not in seen:
        seen.add(id(reason))
        if isinstance(
            reason,
            (
                WorltyAuthenticationError,
                ClientSSLError,
                ServerFingerprintMismatch,
                ssl.SSLError,
            ),
        ):
            return False
        transport_error |= isinstance(reason, ClientConnectionError)
        os_error = (
            reason.os_error if isinstance(reason, ClientConnectorError) else reason
        )
        if reset is None and isinstance(os_error, OSError):
            reset = os_error.errno == errno.ECONNRESET and not isinstance(
                os_error, TimeoutError
            )
        reason = reason.__cause__ or reason.__context__
    return transport_error and reset is True


async def async_probe_v1_device(hass, *, host: str, port: int, access_token: str):
    """Load the classic adapter only for identified or explicitly selected pads."""
    from .v1 import (
        WorltyV1AuthenticationError,
        WorltyV1ConnectionError,
    )
    from .v1 import (
        async_probe_device as probe_v1,
    )

    try:
        return await probe_v1(hass, host, port, access_token)
    except WorltyV1AuthenticationError as err:
        raise WorltyAuthenticationError("PAD rejected the access token") from err
    except WorltyV1ConnectionError as err:
        raise WorltyConnectionError("클래식 패드를 인증할 수 없습니다") from err


def _entry_title(name: str, device_id: str) -> str:
    """Build a title from the device name and stable identity."""
    return config_entry_title(name, device_id)


class WorltyCoreConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Discover devices, pin certificate keys, and establish connections."""

    VERSION = 2

    def __init__(self) -> None:
        """Initialize discovery information and registration state."""
        self._discovery: dict[str, Any] = {}
        self._hub_choices: dict[str, _HubCandidate] = {}
        self._connection: dict[str, Any] = {}
        self._registration_task: asyncio.Task[dict[str, Any]] | None = None
        self._registration_proof: dict[str, str] | None = None
        self._resume_generation: str | None = None
        self._pair_receipt_received = False
        self._proposal_attempted = False
        self._reauth_entry: ConfigEntry | None = None
        self._reauth_original_data: dict[str, Any] | None = None
        self._pending_rebind = False
        self._protocol = PROTOCOL_V2

    def _flow_name(self) -> str:
        """Return the name currently shown in the setup flow."""
        if self._reauth_entry is not None:
            return getattr(self._reauth_entry, "title", "") or "Worlty"
        return self._discovery.get("name") or "Worlty"

    def _set_flow_name(self, name: str) -> None:
        """Store the device name shown in the setup flow."""
        self.context["title_placeholders"] = {"name": name}

    def _discovery_snapshot_matches(
        self,
        entry: ConfigEntry,
        original: dict[str, Any],
        unique_id: str | None,
        keys: tuple[str, ...],
    ) -> bool:
        """Reject a probe result if its entry or trusted endpoint changed."""
        return (
            any(
                candidate is entry
                for candidate in self.hass.config_entries.async_entries(DOMAIN)
            )
            and getattr(entry, "disabled_by", None) is None
            and getattr(entry, "unique_id", None) == unique_id
            and all(entry.data.get(key) == original.get(key) for key in keys)
        )

    async def async_step_reconfigure(self, user_input=None):
        """Register an existing device using the same approval and identity checks."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None or entry.domain != DOMAIN:
            return self.async_abort(reason="authentication_failed")
        return await self.async_step_reauth(entry.data)

    async def async_step_reauth(self, entry_data):
        """Find the existing entry and begin reauthentication."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        if self._reauth_entry is None or self._reauth_entry.domain != DOMAIN:
            return self.async_abort(reason="authentication_failed")
        self._reauth_original_data = dict(self._reauth_entry.data)
        self._set_flow_name(self._flow_name())
        if self._reauth_original_data.get(CONF_PROTOCOL) == PROTOCOL_V1:
            self._protocol = PROTOCOL_V1
            return await self.async_step_token()
        if (
            any(
                not isinstance(self._reauth_original_data.get(key), str)
                or not self._reauth_original_data[key]
                for key in (
                    CONF_HOST,
                    CONF_TLS_HOSTNAME,
                    CONF_DEVICE_ID,
                    CONF_TLS_TARGET_ID,
                    CONF_TLS_SPKI_SHA256,
                    CONF_CLIENT_ID,
                    CONF_HA_INSTANCE_ID,
                )
            )
            or type(self._reauth_original_data.get(CONF_PORT)) is not int
        ):
            return self.async_abort(reason="authentication_failed")
        return await self.async_step_user()

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo):
        """Offer advertised pairing and safely update existing device addresses."""
        if discovery_info.type not in _HUB_SERVICES:
            return self.async_abort(reason="invalid_discovery")
        if not _hub_profile_matches(discovery_info.properties):
            # Do not reinterpret corrupt, future-format, or failed hub records as
            # classic pads.
            if discovery_info.type == "_worlty-pair._tcp.local." or any(
                key in discovery_info.properties
                or key.encode() in discovery_info.properties
                for key, _ in _DISCOVERY_PROFILE
            ):
                return self.async_abort(reason="invalid_discovery")
            return await self._async_discover_v1(discovery_info)
        try:
            tls_hostname = normalize_tls_hostname(discovery_info.hostname)
        except WorltyAuthenticationError:
            return self.async_abort(reason="invalid_discovery")
        host = (
            discovery_info.host.strip() if isinstance(discovery_info.host, str) else ""
        )
        port = discovery_info.port
        if not host or type(port) is not int or not 1 <= port <= 65535:
            return self.async_abort(reason="invalid_discovery")
        return await self._async_discover_hub(
            host,
            port,
            tls_hostname,
            allow_new=discovery_info.type == "_worlty-pair._tcp.local.",
            name=_discovery_name(discovery_info, ""),
        )

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo):
        """Use DHCP addresses while retaining hub TLS and app approval checks."""
        mac = _hardware_id(discovery_info.macaddress)
        try:
            address = IPv4Address(discovery_info.ip)
        except ValueError:
            return self.async_abort(reason="invalid_discovery")
        if (
            not mac
            or address.is_unspecified
            or address.is_multicast
            or address.is_loopback
        ):
            return self.async_abort(reason="invalid_discovery")
        return await self._async_discover_hub(
            str(address),
            DEFAULT_PORT,
            hub_tls_name(mac),
            allow_new=bool(_dhcp_hub_id(discovery_info)),
            dhcp_mac=mac,
        )

    async def _async_discover_hub(
        self,
        host: str,
        port: int,
        tls_hostname: str,
        *,
        allow_new: bool,
        name: str = "",
        dhcp_mac: str | None = None,
    ):
        """Share identification, duplicate handling and approval between discovery sources."""
        entries = [
            entry
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if entry.data.get(CONF_PROTOCOL, PROTOCOL_V2) == PROTOCOL_V2
        ]
        known = next(
            (
                entry
                for entry in entries
                if (
                    entry.data.get(CONF_TLS_TARGET_ID) == dhcp_mac
                    if dhcp_mac is not None
                    else entry.data.get(CONF_TLS_HOSTNAME) == tls_hostname
                )
            ),
            None,
        )
        original = dict(known.data) if known is not None else None
        original_unique_id = getattr(known, "unique_id", None)
        if known is not None and getattr(known, "disabled_by", None) is not None:
            await self.async_set_unique_id(known.data[CONF_DEVICE_ID])
            return self.async_abort(reason="already_configured")
        if original is not None and dhcp_mac is not None:
            port = original.get(CONF_PORT)
            tls_hostname = original.get(CONF_TLS_HOSTNAME)
            if (
                type(port) is not int
                or not 1 <= port <= 65535
                or not isinstance(tls_hostname, str)
            ):
                return self.async_abort(reason="invalid_discovery")
        if (
            known is not None
            and known.data.get(CONF_HOST) == host
            and known.data.get(CONF_PORT) == port
        ):
            # Discovery suppresses duplicate UI but does not establish trust.
            # An unchanged configured endpoint needs no reconnection.
            await self.async_set_unique_id(known.data[CONF_DEVICE_ID])
            return self.async_abort(reason="already_configured")
        if known is None and not allow_new:
            return self.async_abort(
                reason="registration_not_open"
                if dhcp_mac is None
                else "invalid_discovery"
            )
        session = async_get_clientsession(self.hass)
        for attempt in range(len(_DISCOVERY_IPV4_RESET_DELAYS) + 1):
            try:
                candidate = await async_probe_device(
                    session, host=host, port=port, tls_hostname=tls_hostname
                )
            except (WorltyConnectionError, TimeoutError) as error:
                if attempt == len(
                    _DISCOVERY_IPV4_RESET_DELAYS
                ) or not _discovery_ipv4_connection_reset(host, error):
                    return self.async_abort(reason="cannot_connect")
                delay = _DISCOVERY_IPV4_RESET_DELAYS[attempt]
                _LOGGER.debug(
                    "Retrying Local discovery probe on the same IPv4 after ECONNRESET in %ds",
                    delay,
                )
                await asyncio.sleep(delay)
            except (WorltyAuthenticationError, ValueError):
                return self.async_abort(reason="authentication_failed")
            else:
                break
        if dhcp_mac is not None and candidate[CONF_TLS_TARGET_ID] != dhcp_mac:
            return self.async_abort(reason="pin_mismatch")
        if known is None:
            entries = [
                entry
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if entry.data.get(CONF_PROTOCOL, PROTOCOL_V2) == PROTOCOL_V2
            ]
            known = next(
                (
                    entry
                    for entry in entries
                    if entry.data.get(CONF_DEVICE_ID) == candidate[CONF_DEVICE_ID]
                    or entry.data.get(CONF_TLS_TARGET_ID)
                    == candidate[CONF_TLS_TARGET_ID]
                ),
                None,
            )
            if known is not None:
                if dhcp_mac is not None:
                    return self.async_abort(reason="already_configured")
                original = dict(known.data)
                original_unique_id = getattr(known, "unique_id", None)
        if known is not None:
            if original is None or not self._discovery_snapshot_matches(
                known, original, original_unique_id, _REAUTH_TRUST_KEYS
            ):
                return self.async_abort(reason="already_configured")
            if any(
                known.data.get(key) != candidate[key]
                for key in (CONF_DEVICE_ID, CONF_TLS_TARGET_ID, CONF_TLS_SPKI_SHA256)
            ):
                return self.async_abort(reason="pin_mismatch")
            endpoint = {CONF_HOST: host}
            if dhcp_mac is None:
                endpoint.update({CONF_PORT: port, CONF_TLS_HOSTNAME: tls_hostname})
            self.hass.config_entries.async_update_entry(
                known, data={**known.data, **endpoint}
            )
            await self.async_set_unique_id(candidate[CONF_DEVICE_ID])
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(candidate[CONF_DEVICE_ID])
        self._abort_if_unique_id_configured()
        self._discovery = {
            CONF_HOST: host,
            CONF_PORT: port,
            CONF_TLS_HOSTNAME: tls_hostname,
            **candidate,
            "name": name or default_pad_name(candidate[CONF_TLS_TARGET_ID]),
        }
        self._set_flow_name(self._discovery["name"])
        return await self.async_step_user()

    async def _async_discover_v1(self, info: ZeroconfServiceInfo):
        """Discover classic pads and authenticate changed registered addresses."""
        mac = _hardware_id(_txt_value(info.properties, "id"))
        host = info.host.strip() if isinstance(info.host, str) else ""
        if (
            not mac
            or not _txt_value(info.properties, "name").strip()
            or not host
            or type(info.port) is not int
            or not 1 <= info.port <= 65535
            or info.port == 80
        ):
            return self.async_abort(reason="invalid_discovery")
        await self.async_set_unique_id(f"v1_{mac.lower()}")
        known = next(
            (
                entry
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1
                and _hardware_id(str(entry.data.get("mac_address", ""))) == mac
            ),
            None,
        )
        if known is not None:
            if getattr(known, "disabled_by", None) is not None or (
                known.data.get(CONF_HOST) == host
                and known.data.get(CONF_PORT) == info.port
            ):
                return self.async_abort(reason="already_configured")
            original = dict(known.data)
            original_unique_id = getattr(known, "unique_id", None)
            token = original.get(CONF_ACCESS_TOKEN)
            device_id = original.get(CONF_DEVICE_ID)
            if not isinstance(token, str) or not token.strip() or not device_id:
                return self.async_abort(reason="authentication_failed")
            try:
                candidate = await async_probe_v1_device(
                    self.hass, host=host, port=info.port, access_token=token
                )
            except (WorltyConnectionError, TimeoutError):
                return self.async_abort(reason="cannot_connect")
            except WorltyAuthenticationError:
                return self.async_abort(reason="authentication_failed")
            if (
                candidate.get("mac_address") != mac
                or candidate.get(CONF_DEVICE_ID) != device_id
            ):
                return self.async_abort(reason="authentication_failed")
            if not self._discovery_snapshot_matches(
                known, original, original_unique_id, _V1_ADDRESS_TRUST_KEYS
            ):
                return self.async_abort(reason="already_configured")
            self.hass.config_entries.async_update_entry(
                known, data={**known.data, CONF_HOST: host, CONF_PORT: info.port}
            )
            self.hass.config_entries.async_schedule_reload(known.entry_id)
            return self.async_abort(reason="already_configured")
        self._abort_if_unique_id_configured()
        self._protocol = PROTOCOL_V1
        self._discovery = {
            CONF_HOST: host,
            CONF_PORT: info.port,
            "mac_address": mac,
            "name": _discovery_name(info, f"Worlty_{mac[-6:].lower()}"),
        }
        self._set_flow_name(self._discovery["name"])
        return await self.async_step_token()

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Use discovery directly and offer connection methods only for manual setup."""
        if self._protocol == PROTOCOL_V1:
            return await self.async_step_token(user_input)
        if (
            self._discovery
            or self._reauth_entry is not None
            or self._registration_task is not None
            or user_input is not None
        ):
            return await self.async_step_approval(user_input)
        return self.async_show_menu(step_id="user", menu_options=["hub", "token"])

    def _cached_dhcp(self) -> list[DhcpServiceInfo]:
        """Return the shared DHCP cache when the integration is loaded."""
        if "dhcp" not in self.hass.config.components:
            return []
        from homeassistant.components.dhcp import async_discovered_service_info

        return async_discovered_service_info(self.hass)

    async def _async_cached_zeroconf_hubs(self) -> dict[str, _HubCandidate]:
        """Read complete hub records from HA's shared mDNS cache."""
        if "zeroconf" not in self.hass.config.components:
            return {}
        from homeassistant.components import zeroconf
        from zeroconf import DNSPointer, IPVersion, current_time_millis
        from zeroconf.asyncio import AsyncServiceInfo

        zc = (await zeroconf.async_get_async_instance(self.hass)).zeroconf
        now = current_time_millis()
        hubs = {}
        for service in _HUB_SERVICES:
            for record in zc.cache.async_entries_with_name(service):
                if (
                    not isinstance(record, DNSPointer)
                    or record.is_expired(now)
                    or not record.alias.lower().endswith(f".{service}")
                ):
                    continue
                info = AsyncServiceInfo(service, record.alias)
                if not info.load_from_cache(zc, now) or not _hub_profile_matches(
                    info.properties
                ):
                    continue
                addresses = (
                    info.parsed_scoped_addresses(IPVersion.V4Only)
                    or info.parsed_scoped_addresses()
                )
                if not addresses or not info.server or not info.port:
                    continue
                try:
                    tls_name = normalize_tls_hostname(info.server)
                except WorltyAuthenticationError:
                    continue
                fallback = tls_name.removesuffix(".local")
                name = _display_name(_txt_value(info.properties, "name"), fallback)
                hubs.setdefault(
                    tls_name, _HubCandidate(addresses[0], info.port, tls_name, name)
                )
        return hubs

    def _hub_is_registered(self, tls_name: str, target_id: str) -> bool:
        """Hide registered hubs using their saved hardware identity or TLS name."""
        return any(
            entry.data.get(CONF_PROTOCOL, PROTOCOL_V2) == PROTOCOL_V2
            and (
                entry.data.get(CONF_TLS_TARGET_ID) == target_id
                if target_id
                else entry.data.get(CONF_TLS_HOSTNAME) == tls_name
            )
            for entry in self.hass.config_entries.async_entries(DOMAIN)
        )

    async def _async_find_hub_choices(self) -> dict[str, _HubCandidate]:
        """Prefer a cached mDNS endpoint or use the DHCP address for the same hub."""
        mdns = await self._async_cached_zeroconf_hubs()
        dhcp: dict[str, dict[str, _HubCandidate]] = {}
        for info in self._cached_dhcp():
            if not (mac := _dhcp_hub_id(info)):
                continue
            try:
                address = IPv4Address(info.ip)
            except ValueError:
                continue
            if address.is_unspecified or address.is_multicast or address.is_loopback:
                continue
            tls_name = hub_tls_name(mac)
            dhcp.setdefault(tls_name, {})[mac] = _HubCandidate(
                str(address), DEFAULT_PORT, tls_name, default_pad_name(mac), mac
            )
        hubs = []
        for tls_name, by_mac in dhcp.items():
            advertised = mdns.pop(tls_name, None)
            if advertised and len(by_mac) == 1:
                leased = next(iter(by_mac.values()))
                primary = (advertised.host, advertised.port)
                fallback = (leased.host, leased.port)
                hubs.append(
                    replace(
                        advertised,
                        target_id=leased.target_id,
                        fallback_endpoint=fallback if primary != fallback else None,
                    )
                )
            else:
                hubs.extend(by_mac.values())
        hubs.extend(mdns.values())
        return {
            f"{hub.name} ({hub.host})": hub
            for hub in sorted(hubs, key=lambda item: (item.name.casefold(), item.host))
            if not self._hub_is_registered(hub.tls_hostname, hub.target_id)
        }

    async def async_step_hub(self, user_input: dict[str, Any] | None = None):
        """Choose a discovered hub or enter its address directly."""
        errors: dict[str, str] = {}
        if user_input is None:
            self._hub_choices = await self._async_find_hub_choices()
            if not self._hub_choices:
                return await self.async_step_approval()
        else:
            selected = user_input.get("hub")
            if selected == _MANUAL_HUB_ADDRESS:
                return await self.async_step_approval()
            hub = self._hub_choices.get(selected) if isinstance(selected, str) else None
            if hub is not None:
                if self._hub_is_registered(hub.tls_hostname, hub.target_id):
                    return self.async_abort(reason="already_configured")
                self._discovery = {
                    CONF_HOST: hub.host,
                    CONF_PORT: hub.port,
                    CONF_TLS_HOSTNAME: hub.tls_hostname,
                    CONF_TLS_TARGET_ID: hub.target_id,
                    "fallback_endpoint": hub.fallback_endpoint,
                    "name": hub.name,
                }
                result = await self.async_step_approval({})
                if result["type"] != "form":
                    return result
                errors = result["errors"]
                self._discovery = {}
            else:
                errors["base"] = "invalid_input"
        return self.async_show_form(
            step_id="hub",
            data_schema=vol.Schema(
                {
                    vol.Required("hub"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[*self._hub_choices, _MANUAL_HUB_ADDRESS],
                            translation_key="worlty_hub_choice",
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_token(self, user_input: dict[str, Any] | None = None):
        """Authenticate a classic pad once and retain its protocol and hardware ID."""
        original = self._reauth_original_data or {}
        if original and original.get(CONF_PROTOCOL) != PROTOCOL_V1:
            return self.async_abort(reason="authentication_failed")
        self._protocol = PROTOCOL_V1
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = self._discovery.get(CONF_HOST) or user_input.get(
                    CONF_HOST, original.get(CONF_HOST)
                )
                port = self._discovery.get(CONF_PORT) or user_input.get(
                    CONF_PORT, original.get(CONF_PORT)
                )
                token = user_input.get(CONF_ACCESS_TOKEN)
                if (
                    not isinstance(host, str)
                    or not host.strip()
                    or type(port) is not int
                    or not 1 <= port <= 65535
                    or not isinstance(token, str)
                    or not token.strip()
                ):
                    raise ValueError("클래식 패드 연결 정보가 올바르지 않습니다")
                candidate = await async_probe_v1_device(
                    self.hass, host=host.strip(), port=port, access_token=token
                )
                expected_mac = self._discovery.get("mac_address") or original.get(
                    "mac_address"
                )
                if (
                    expected_mac
                    and candidate["mac_address"] != expected_mac
                    or original
                    and candidate[CONF_DEVICE_ID] != original[CONF_DEVICE_ID]
                    or original
                    and any(
                        self._reauth_entry.data.get(key) != original.get(key)
                        for key in (
                            CONF_PROTOCOL,
                            CONF_HOST,
                            CONF_PORT,
                            CONF_ACCESS_TOKEN,
                            CONF_DEVICE_ID,
                            "mac_address",
                        )
                    )
                ):
                    errors["base"] = "identity_mismatch"
                else:
                    await self.async_set_unique_id(
                        f"v1_{candidate['mac_address'].lower()}"
                    )
                    name = _display_name(candidate["name"], self._flow_name())
                    data = {
                        CONF_PROTOCOL: PROTOCOL_V1,
                        CONF_HOST: host.strip(),
                        CONF_PORT: port,
                        CONF_ACCESS_TOKEN: token,
                        CONF_DEVICE_ID: candidate["device_id"],
                        "mac_address": candidate["mac_address"],
                        CONF_PAD_NAME: name,
                    }
                    if self._reauth_entry is not None:
                        self.hass.config_entries.async_update_entry(
                            self._reauth_entry, data={**self._reauth_entry.data, **data}
                        )
                        await self.hass.config_entries.async_reload(
                            self._reauth_entry.entry_id
                        )
                        return self.async_abort(reason="reauth_successful")
                    self._abort_if_unique_id_configured()
                    self._set_flow_name(name)
                    return self.async_create_entry(title=name, data=data)
            except WorltyAuthenticationError:
                errors["base"] = "invalid_access_token"
            except (WorltyConnectionError, TimeoutError):
                errors["base"] = "cannot_connect"
            except (ValueError, TypeError, KeyError):
                errors["base"] = "invalid_input"
        schema: dict[Any, Any] = {}
        if not self._discovery:
            schema[vol.Required(CONF_HOST, default=original.get(CONF_HOST, ""))] = str
            port_options = (
                {"default": original[CONF_PORT]} if CONF_PORT in original else {}
            )
            schema[vol.Required(CONF_PORT, **port_options)] = vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            )
        schema[vol.Required(CONF_ACCESS_TOKEN)] = str
        return self.async_show_form(
            step_id="token",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"name": self._flow_name()},
        )

    async def async_step_approval(self, user_input: dict[str, Any] | None = None):
        """Verify identity after discovery confirmation or manual address entry."""
        if (
            self._reauth_original_data
            and self._reauth_original_data.get(CONF_PROTOCOL) == PROTOCOL_V1
        ):
            return self.async_abort(reason="authentication_failed")
        if self._hub_reauth_entry_removed():
            self._cancel_registration()
            return self.async_abort(reason="hub_entry_removed")
        if self._registration_task is not None:
            return await self.async_step_registration()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                original = self._reauth_original_data or {}
                details = user_input.get(_CONNECTION_DETAILS, user_input)
                host = str(
                    self._discovery.get(CONF_HOST)
                    or user_input.get(CONF_HOST, original.get(CONF_HOST, ""))
                ).strip()
                port_default = original.get(CONF_PORT, DEFAULT_PORT)
                entered_port = details.get(CONF_PORT)
                if entered_port is None or (
                    isinstance(entered_port, str) and not entered_port.strip()
                ):
                    entered_port = port_default
                port = int(self._discovery.get(CONF_PORT) or entered_port)
                if not host or not 1 <= port <= 65535:
                    raise ValueError("invalid PAD identity")
                expected_target = self._discovery.get(CONF_TLS_TARGET_ID)
                expected_pin = None
                tls_name = self._discovery.get(CONF_TLS_HOSTNAME)
                if not tls_name:
                    try:
                        address = ip_address(host)
                    except ValueError:
                        tls_name = normalize_tls_hostname(host)
                    else:
                        if address.is_unspecified or address.is_multicast:
                            raise ValueError("invalid hub address")
                        tls_name = original.get(CONF_TLS_HOSTNAME)
                        if not tls_name:
                            (
                                expected_target,
                                expected_pin,
                            ) = await async_read_hub_certificate(address, port)
                            tls_name = hub_tls_name(expected_target)
                self._connection = {
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_TLS_HOSTNAME: tls_name,
                }
                candidate = await self._async_probe_approval_endpoint()
                if expected_pin and candidate[CONF_TLS_SPKI_SHA256] != expected_pin:
                    raise WorltyPinMismatchError(
                        "Hub public key changed during discovery"
                    )
                if expected_target and candidate[CONF_TLS_TARGET_ID] != expected_target:
                    raise WorltyPinMismatchError(
                        "PAD TLS hardware identity does not match the selected hub"
                    )
                if CONF_DEVICE_ID in self._discovery and any(
                    candidate[key] != self._discovery[key]
                    for key in (
                        CONF_DEVICE_ID,
                        CONF_TLS_TARGET_ID,
                        CONF_TLS_SPKI_SHA256,
                    )
                ):
                    raise WorltyPinMismatchError(
                        "discovered PAD identity changed before confirmation"
                    )
                if self._reauth_entry is not None and any(
                    candidate[key] != original[key]
                    for key in (CONF_DEVICE_ID, CONF_TLS_TARGET_ID)
                ):
                    raise WorltyPinMismatchError(
                        "reauthentication cannot replace the PAD identity"
                    )
                self._connection.update(candidate)
                self._set_flow_name(
                    self._discovery.get("name")
                    or default_pad_name(candidate[CONF_TLS_TARGET_ID])
                )
                await self.async_set_unique_id(
                    self._connection[CONF_DEVICE_ID],
                    raise_on_progress=self.context.get("source") != "user",
                )
                if self._reauth_entry is None:
                    if self._hub_is_registered(tls_name, candidate[CONF_TLS_TARGET_ID]):
                        return self.async_abort(reason="already_configured")
                    self._abort_if_unique_id_configured()
                generation = str(details.get(CONF_BINDING_GENERATION) or "").strip()
                if generation and not valid_binding_generation(generation):
                    raise ValueError("invalid binding generation")
                rebind = (
                    self._reauth_entry is not None
                    and candidate[CONF_TLS_SPKI_SHA256]
                    != original[CONF_TLS_SPKI_SHA256]
                )
                if rebind and generation:
                    raise ValueError("new TLS key requires a fresh PAD approval")
                self._resume_generation = generation or None
                self._pending_rebind = rebind
            except (WorltyPinMismatchError, WorltyIdentityMismatchError):
                errors["base"] = "pin_mismatch"
            except (WorltyConnectionError, TimeoutError) as err:
                timeout = isinstance(err, TimeoutError) or isinstance(
                    err.__cause__, TimeoutError
                )
                _LOGGER.warning(
                    "Local identity probe failed: %s",
                    "TimeoutError" if timeout else type(err.__cause__ or err).__name__,
                )
                errors["base"] = "connection_timeout" if timeout else "cannot_connect"
            except (TypeError, ValueError, KeyError, WorltyAuthenticationError):
                errors["base"] = "invalid_input"
            else:
                if self._pending_rebind:
                    return await self.async_step_confirm_rebind()
                return await self.async_step_registration()
        schema: dict[Any, Any] = {}
        details_schema: dict[Any, Any] = {
            vol.Optional(CONF_BINDING_GENERATION, default=""): str
        }
        if not self._discovery:
            host_key = (
                vol.Required(CONF_HOST, default=self._reauth_original_data[CONF_HOST])
                if self._reauth_original_data is not None
                else vol.Required(CONF_HOST)
            )
            schema[host_key] = str
            port_default = (self._reauth_original_data or {}).get(
                CONF_PORT, DEFAULT_PORT
            )
            details_schema[vol.Optional(CONF_PORT, default=str(port_default))] = (
                selector.TextSelector(selector.TextSelectorConfig())
            )
        schema[vol.Optional(_CONNECTION_DETAILS)] = section(
            vol.Schema(details_schema), {"collapsed": True}
        )
        form_schema = vol.Schema(schema)
        if self._reauth_entry is not None:
            form_schema = self.add_suggested_values_to_schema(
                form_schema, self._reauth_entry.data
            )
        return self.async_show_form(
            step_id="approval",
            data_schema=form_schema,
            errors=errors,
            description_placeholders={
                "scopes": ", ".join(AUTH_SCOPES),
                "name": self._flow_name(),
            },
        )

    async def _async_probe_approval_endpoint(self) -> dict[str, str]:
        """Try the alternate cached address only if the first cannot be reached."""
        session = async_get_clientsession(self.hass)
        tls_name = self._connection[CONF_TLS_HOSTNAME]
        try:
            return await async_probe_device(
                session,
                host=self._connection[CONF_HOST],
                port=self._connection[CONF_PORT],
                tls_hostname=tls_name,
            )
        except (WorltyConnectionError, TimeoutError) as err:
            fallback = self._discovery.get("fallback_endpoint")
            if (
                not fallback
                or not self._discovery.get(CONF_TLS_TARGET_ID)
                or isinstance(err.__cause__, ClientSSLError)
            ):
                raise
            host, port = fallback
            candidate = await async_probe_device(
                session, host=host, port=port, tls_hostname=tls_name
            )
            if candidate[CONF_TLS_TARGET_ID] != self._discovery[CONF_TLS_TARGET_ID]:
                raise WorltyPinMismatchError(
                    "Alternate address belongs to a different hub"
                ) from err
            self._connection.update({CONF_HOST: host, CONF_PORT: port})
            return candidate

    async def async_step_confirm_rebind(self, user_input: dict[str, Any] | None = None):
        """Require explicit administrator action when the TLS key changes."""
        if not self._pending_rebind or self._reauth_original_data is None:
            return self.async_abort(reason="authentication_failed")
        if user_input is not None and user_input.get("confirm") is True:
            self._pending_rebind = False
            return await self.async_step_registration()
        return self.async_show_form(
            step_id="confirm_rebind",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            errors={"base": "confirmation_required"} if user_input is not None else {},
            description_placeholders={
                "device_id": self._reauth_original_data[CONF_DEVICE_ID],
                "target_id": self._reauth_original_data[CONF_TLS_TARGET_ID],
                "old_pin": self._reauth_original_data[CONF_TLS_SPKI_SHA256],
                "new_pin": self._connection[CONF_TLS_SPKI_SHA256],
            },
        )

    def _hub_reauth_entry_removed(self) -> bool:
        """Detect an entry removed while a separate configuration flow is open."""
        entry = self._reauth_entry
        return (
            entry is not None
            and self.hass.config_entries.async_get_entry(entry.entry_id) is not entry
        )

    def _reauth_entry_unchanged(self) -> bool:
        """Check that reauthentication still targets the original trust data."""
        if self._reauth_entry is None:
            return True
        original = self._reauth_original_data
        return (
            original is not None
            and not self._hub_reauth_entry_removed()
            and all(
                self._reauth_entry.data.get(key) == original.get(key)
                for key in _REAUTH_TRUST_KEYS
            )
        )

    async def _register(self) -> dict[str, Any]:
        """Complete registration within its approval deadline."""
        deadline = asyncio.get_running_loop().time() + 600.0
        async with asyncio.timeout_at(deadline):
            return await self._register_until(deadline)

    async def _register_until(self, deadline: float) -> dict[str, Any]:
        """Register and authenticate the selected device before the deadline."""
        candidate = dict(self._connection)
        original = self._reauth_original_data
        identity = await async_get_client_identity(
            self.hass,
            client_id=original[CONF_CLIENT_ID] if original is not None else None,
        )
        if original is not None and (
            identity.client_id != original[CONF_CLIENT_ID]
            or identity.ha_instance_id != original[CONF_HA_INSTANCE_ID]
        ):
            raise WorltyClientIdentityUnavailableError(
                "stored HA pairing principal changed"
            )
        session = async_get_clientsession(self.hass)
        connection = dict(
            host=candidate[CONF_HOST],
            port=candidate[CONF_PORT],
            tls_hostname=candidate[CONF_TLS_HOSTNAME],
            expected_device_id=candidate[CONF_DEVICE_ID],
            expected_target_id=candidate[CONF_TLS_TARGET_ID],
            expected_pin=candidate[CONF_TLS_SPKI_SHA256],
        )
        # This caps the legacy WDP registration window.
        # The hub's original window and transport deadline may expire earlier.
        if self._resume_generation is None:
            task = asyncio.current_task()

            def proposal_ready(window_id: str, request_digest: str) -> None:
                # Eager tasks may start before assignment to _registration_task.
                """Expose the current proposal proof while approval is pending."""
                if (
                    task is not None
                    and (
                        self._registration_task is None
                        or task is self._registration_task
                    )
                    and not task.done()
                    and not task.cancelling()
                    and self._resume_generation is None
                ):
                    self._proposal_attempted = True
                    self._registration_proof = {
                        "window_id": window_id,
                        "request_digest": request_digest,
                    }

            try:
                scopes, generation = await async_pair_device(
                    session,
                    **connection,
                    identity=identity,
                    approval_deadline=deadline,
                    proposal_ready=proposal_ready,
                )
            finally:
                if self._registration_task is None or task is self._registration_task:
                    self._registration_proof = None
            # Keep the hub's durable approval receipt even if later authentication
            # fails.
            self._resume_generation = generation
            self._pair_receipt_received = True
        else:
            # Recover approval saved before the HA entry was created.
            # Access still requires proof of possession of the existing key.
            scopes, generation = AUTH_SCOPES, self._resume_generation
        client = WorltyLocalClient(
            session,
            **connection,
            binding_generation=generation,
            identity=identity,
            message_handler=_ignore_message,
            requested_scopes=scopes,
        )
        try:
            device_id = await client.async_connect()
        finally:
            await client.async_disconnect()
        pad_name = self._discovery.get("name") or default_pad_name(
            candidate[CONF_TLS_TARGET_ID]
        )
        return {
            **candidate,
            CONF_PROTOCOL: PROTOCOL_V2,
            CONF_DEVICE_ID: device_id,
            CONF_PAD_NAME: pad_name,
            CONF_CLIENT_ID: identity.client_id,
            CONF_HA_INSTANCE_ID: identity.ha_instance_id,
            CONF_AUTH_SCOPES: list(scopes),
            CONF_BINDING_GENERATION: generation,
        }

    async def async_step_registration(self, user_input=None):
        """Keep one cancellable approval wait across UI refreshes."""
        if self._hub_reauth_entry_removed():
            self._cancel_registration()
            return self.async_abort(reason="hub_entry_removed")
        if self._pending_rebind:
            return await self.async_step_confirm_rebind()
        if any(
            key not in self._connection
            for key in (
                CONF_HOST,
                CONF_PORT,
                CONF_TLS_HOSTNAME,
                CONF_DEVICE_ID,
                CONF_TLS_TARGET_ID,
                CONF_TLS_SPKI_SHA256,
            )
        ):
            return self.async_abort(reason="invalid_input")
        if not self._reauth_entry_unchanged():
            self._cancel_registration()
            return self.async_abort(reason="pin_mismatch")
        if self._registration_task is None:
            self._registration_proof = None
            self._proposal_attempted = False
            self._registration_task = self.hass.async_create_task(self._register())
        if not self._registration_task.done():
            return self.async_show_progress(
                step_id="registration",
                progress_action="registration",
                progress_task=self._registration_task,
                description_placeholders=(
                    dict(self._registration_proof or {})
                    if not self._registration_task.cancelling()
                    else {}
                ),
            )
        self._registration_proof = None
        return self.async_show_progress_done(next_step_id="finish")

    async def async_step_finish(self, user_input=None):
        """Check registration results and create or update the config entry."""
        if self._registration_task is None:
            return self.async_abort(reason="invalid_input")
        if self._hub_reauth_entry_removed():
            self._cancel_registration()
            return self.async_abort(reason="hub_entry_removed")
        try:
            data = self._registration_task.result()
        except WorltyIdentityMismatchError:
            return self.async_abort(reason="pin_mismatch")
        except WorltyRegistrationUnavailableError:
            return await self.async_step_registration_unavailable()
        except WorltyApprovalUnconfirmedError:
            return await self.async_step_approval_unconfirmed()
        except WorltyClientIdentityUnavailableError:
            return self.async_abort(reason="hub_identity_unavailable")
        except WorltyAuthenticationError:
            if self._pair_receipt_received:
                return await self.async_step_retry()
            if self._resume_generation is not None:
                self._resume_generation = None
                return await self.async_step_approval_unconfirmed()
            return self.async_abort(reason="authentication_failed")
        except WorltyRequestError:
            return self.async_abort(reason="authentication_failed")
        except (WorltyConnectionError, TimeoutError) as err:
            if self._resume_generation is not None:
                return await self.async_step_retry()
            if self._proposal_attempted:
                return await self.async_step_approval_unconfirmed()
            if isinstance(err, TimeoutError) or isinstance(err.__cause__, TimeoutError):
                return await self.async_step_registration_timeout()
            _LOGGER.warning(
                "Local registration failed: %s", type(err.__cause__ or err).__name__
            )
            return self.async_abort(reason="cannot_connect")
        except (TypeError, ValueError):
            return self.async_abort(reason="invalid_input")
        if self._reauth_entry is not None:
            original = self._reauth_original_data
            if not self._reauth_entry_unchanged() or any(
                data[key] != original[key]
                for key in (
                    CONF_DEVICE_ID,
                    CONF_TLS_TARGET_ID,
                    CONF_CLIENT_ID,
                    CONF_HA_INSTANCE_ID,
                )
            ):
                return self.async_abort(reason="pin_mismatch")
            entry = self._reauth_entry
            updated = {
                **entry.data,
                **{
                    key: data[key]
                    for key in (
                        CONF_TLS_SPKI_SHA256,
                        CONF_BINDING_GENERATION,
                        CONF_AUTH_SCOPES,
                        CONF_HOST,
                        CONF_PORT,
                        CONF_TLS_HOSTNAME,
                    )
                },
            }
            # HA schedules the listener in this context. The flow owns the reload
            # so it can report whether the saved connection could be restarted.
            token = HUB_REAUTH_RELOAD_ENTRY.set(entry.entry_id)
            try:
                self.hass.config_entries.async_update_entry(entry, data=updated)
            finally:
                HUB_REAUTH_RELOAD_ENTRY.reset(token)
            try:
                reloaded = await self.hass.config_entries.async_reload(entry.entry_id)
            except (HomeAssistantError, OSError, RuntimeError, ValueError) as err:
                _LOGGER.warning(
                    "Could not reload Worlty Hub after approval (%s)",
                    type(err).__name__,
                )
                reloaded = False
            if self._hub_reauth_entry_removed():
                return self.async_abort(reason="hub_entry_removed")
            if not reloaded:
                return self.async_abort(reason="hub_reauth_reload_failed")
            runtime = getattr(entry, "runtime_data", None)
            if runtime is not None and not runtime.connected:
                return self.async_abort(reason="hub_reauth_waiting")
            return self.async_abort(reason="reauth_successful")
        return self.async_create_entry(
            title=_entry_title(data[CONF_PAD_NAME], data[CONF_DEVICE_ID]), data=data
        )

    def _registration_retry_menu(self, step_id: str):
        """Keep the same hub and give its administrator a single retry action."""
        return self.async_show_menu(
            step_id=step_id,
            menu_options=["retry_registration"],
            description_placeholders={"name": self._flow_name()},
        )

    async def async_step_registration_unavailable(self, user_input=None):
        """Explain what to do when the hub does not accept registration."""
        return self._registration_retry_menu("registration_unavailable")

    async def async_step_registration_timeout(self, user_input=None):
        """Explain that the connection timed out and offer a retry."""
        return self._registration_retry_menu("registration_timeout")

    async def async_step_approval_unconfirmed(self, user_input=None):
        """Ask the administrator to check for approval before sending a new proposal."""
        return self.async_show_menu(
            step_id="approval_unconfirmed",
            menu_options=["retry_registration", "recover_registration"],
            description_placeholders={"name": self._flow_name()},
        )

    async def async_step_recover_registration(self, user_input=None):
        """Authenticate the same selected hub using a confirmed approval number."""
        errors: dict[str, str] = {}
        if user_input is not None:
            generation = str(user_input.get(CONF_BINDING_GENERATION, "")).strip()
            if valid_binding_generation(generation):
                self._resume_generation = generation
                return await self.async_step_retry_registration()
            errors[CONF_BINDING_GENERATION] = "invalid_input"
        return self.async_show_form(
            step_id="recover_registration",
            data_schema=vol.Schema({vol.Required(CONF_BINDING_GENERATION): str}),
            errors=errors,
        )

    async def async_step_retry_registration(self, user_input=None):
        """Retry the selected hub without reopening device selection."""
        self._registration_task = None
        return await self.async_step_registration()

    async def async_step_retry(self, user_input=None):
        """Retry authentication after approval without proposing ADD again."""
        if user_input is not None:
            self._registration_task = None
            return await self.async_step_registration()
        return self.async_show_form(step_id="retry", data_schema=vol.Schema({}))

    def _cancel_registration(self) -> None:
        """Clear the approval proof and stop any pending registration."""
        self._registration_proof = None
        task = self._registration_task
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()

    def async_remove(self) -> None:
        """Stop an approval wait when HA closes the flow."""
        self._cancel_registration()
        super().async_remove()

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry):
        """Select the options flow for the device protocol."""
        if config_entry.data.get(CONF_PROTOCOL) == PROTOCOL_V1:
            return WorltyClassicOptionsFlow()
        return WorltyCoreOptionsFlow()


class _WorltyOptionsSteps:
    """Configure display options for classic pads."""

    async def async_step_init(self, user_input=None):
        """Show the supported options for this config entry."""
        if self.config_entry.data.get(CONF_PROTOCOL) != PROTOCOL_V1:
            return self.async_abort(reason="export_not_enabled")
        errors = {}
        mode = self.config_entry.options.get(CONF_V1_MODE, V1_MODE_BASIC)
        if user_input is not None:
            mode = user_input.get(CONF_V1_MODE)
            if mode in (V1_MODE_BASIC, V1_MODE_ADVANCED):
                return self.async_create_entry(
                    title="", data={**self.config_entry.options, CONF_V1_MODE: mode}
                )
            errors["base"] = "invalid_mode"
            mode = self.config_entry.options.get(CONF_V1_MODE, V1_MODE_BASIC)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_V1_MODE, default=mode): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[V1_MODE_BASIC, V1_MODE_ADVANCED],
                            translation_key=CONF_V1_MODE,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )


class WorltyCoreOptionsFlow(config_entries.OptionsFlow):
    """Confirm a replacement without changing existing HA entity IDs."""

    async def async_step_init(self, user_input=None):
        """Open the hub's replacement confirmation."""
        return await self.async_step_hub_replacement(user_input)

    async def async_step_hub_replacement(self, user_input=None):
        """Let the administrator approve one verified replacement."""
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is None:
            return self.async_abort(reason="hub_no_replacement")
        errors = {}
        if user_input is not None:
            resource_id = user_input.get("replacement")
            selection = getattr(self, "_replacements", {}).get(resource_id)
            if (
                runtime is self._replacement_runtime
                and selection is not None
                and runtime.async_confirm_control_source(resource_id, selection)
            ):
                return self.async_create_entry(
                    title="", data=dict(self.config_entry.options)
                )
            errors["base"] = "hub_replacement_changed"
        self._replacement_runtime = runtime
        self._replacements = runtime.control_source_replacements()
        if not self._replacements:
            return self.async_abort(
                reason="hub_replacement_changed" if errors else "hub_no_replacement"
            )
        registry = er.async_get(self.hass)
        labels = {}
        prefix = f"{self.config_entry.data[CONF_DEVICE_ID]}:"
        for row in er.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            if row.platform == DOMAIN and row.unique_id.startswith(prefix):
                resource_id = row.unique_id[len(prefix) :].partition(":cp:")[0]
                labels.setdefault(
                    resource_id,
                    f"{row.name or row.original_name or row.entity_id} ({row.entity_id})",
                )
        return self.async_show_form(
            step_id="hub_replacement",
            data_schema=vol.Schema(
                {
                    vol.Required("replacement"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                {
                                    "value": resource_id,
                                    "label": labels.get(resource_id, resource_id),
                                }
                                for resource_id in sorted(self._replacements)
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )


class WorltyClassicOptionsFlow(
    _WorltyOptionsSteps, config_entries.OptionsFlowWithReload
):
    """Classic options flow with HA-managed reloads and no update listener."""
