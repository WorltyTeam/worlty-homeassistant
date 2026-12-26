"""Runtime reflecting authenticated hub Device streams in Home Assistant."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import secrets
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .const import (
    CONF_AUTH_SCOPES,
    CONF_BINDING_GENERATION,
    CONF_CLIENT_ID,
    CONF_DEVICE_ID,
    CONF_HA_INSTANCE_ID,
    CONF_TLS_HOSTNAME,
    CONF_TLS_SPKI_SHA256,
    CONF_TLS_TARGET_ID,
    DOMAIN,
    LOCAL_API_SCOPES,
    LOCAL_FAILED_PRECONDITION,
    LOCAL_PERMISSION_DENIED,
    LOCAL_RESNAPSHOT_REQUIRED,
    LOCAL_SNAPSHOT_TOO_LARGE,
)
from .core_state import CoreStateError, restore_stored_state
from .crypto import base64url_decode, base64url_encode
from .device_sync import DeviceSyncReceiver
from .errors import (
    WorltyAuthenticationError,
    WorltyConnectionError,
    WorltyIdentityMismatchError,
    WorltyPinMismatchError,
    WorltyRequestError,
)
from .identity import async_get_client_identity
from .input import input_capability, interphone_modes
from .model import (
    WorltyModel,
    WorltyModelChange,
    WorltyResource,
    event_values,
    projected_entity_ids,
)
from .naming import device_display_name
from .protocol import (
    WorltyLocalClient,
    valid_binding_generation,
)
from .session import PadSession

if TYPE_CHECKING:
    from .coordinator import WorltyCoreCoordinator

_LOGGER = logging.getLogger(__name__)
ModelListener = Callable[[WorltyModelChange], None]
_SERIAL_PROVIDER_ID = 1
_STORE_VERSION = 1
_DEVICE_TRANSFER_TIMEOUT = 30.0
_CONNECTION_GRACE_SECONDS = 60.0
_CONTROL_ERROR_KEYS = {
    str(LOCAL_PERMISSION_DENIED): "hub_control_forbidden",
    "not_authorized": "hub_control_forbidden",
    "10": "hub_control_busy",
    "18": "hub_target_unavailable",
    "29": "hub_control_unconfirmed",
    "invalid_control": "hub_control_changed",
    "control_target_changed": "hub_control_changed",
    "timeout": "hub_control_timeout",
    "send_timeout": "hub_control_send_timeout",
    "control_delivery_unconfirmed": "hub_control_delivery_unconfirmed",
    "sent_unconfirmed": "hub_control_unconfirmed",
    "control_result_mismatch": "hub_control_mismatch",
}


@dataclass(frozen=True, slots=True)
class _ControlResult:
    """One verified item, captured before subsequent observations can change it."""

    epoch: str
    row: dict[str, Any] | None = None
    error: str | None = None
    valid: bool = True


def _control_result(sync, epoch, target, item, before, payload):
    """Correlate the single item and separate the terminal result from its state."""

    error = payload.get("err")
    if "err" in payload:
        if (
            not isinstance(error, dict)
            or type(error.get("code")) is not int
            or "rsn" in payload
            or "d" in payload
        ):
            return None
        row = error.get("item", item)
    else:
        reason = payload.get("rsn")
        if reason not in (
            "accepted",
            "confirmed",
            "confirmed_noop",
            "failed",
            "sent_unconfirmed",
        ):
            return None
        data = payload.get("d")
        if not isinstance(data, dict) or data.get("ep") != epoch:
            return None
        rows = data["st"].get("ent") if isinstance(data.get("st"), dict) else None
        if not isinstance(rows, list) or len(rows) != 1:
            return None
        row = rows[0]
        if (
            not sync.valid_control_row(row)
            or "err" in row
            or row.get("rsn", reason) != reason
        ):
            return None
    if not isinstance(row, dict) or any(row.get(k) != item[k] for k in ("rid", "id")):
        return None
    if error:
        return _ControlResult(epoch, error=str(error["code"]))
    observed = sync.control_observation(target, item, before, row)
    if observed is None:
        return _ControlResult(epoch, error="control_result_mismatch", valid=False)
    observation, stale = observed
    error = "sent_unconfirmed" if stale else None
    if reason not in ("confirmed", "confirmed_noop"):
        error = reason
    return _ControlResult(epoch, observation, error, not stale)


def invalid_control(key="hub_invalid_control"):
    """Build the same translated validation error for hub services and UI actions."""
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


class WorltyRuntime:
    """Owner of one hub's local session, Device state, and HA representation."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize hub connection, model, and HA registration state."""
        self.hass = hass
        self.entry = entry
        self.coordinator: WorltyCoreCoordinator | None = None
        self.model = WorltyModel()
        self.connected = False
        self._control_generation = 0
        # Entities keep their last values for a short disconnection. Control and
        # events always follow the actual connection above.
        self.presenting = False
        self._grace_timer: asyncio.TimerHandle | None = None
        self.pad_session: PadSession | None = None
        self._client: WorltyLocalClient | None = None
        self._connection_task: asyncio.Task[None] | None = None
        self._owned_tasks: set[asyncio.Task[Any]] = set()
        self._stop = asyncio.Event()
        self._listeners: set[ModelListener] = set()
        self._first_connection: asyncio.Future[None] | None = None
        self._store: Store[dict[str, Any]] = Store(
            hass,
            _STORE_VERSION,
            f"{DOMAIN}.{entry.entry_id}.core_state",
            private=True,
        )
        self._control_sources: dict[str, list[str]] = {}
        self._stored_state: dict[str, Any] = {"control_sources": self._control_sources}
        self._device_sync = DeviceSyncReceiver(self.model)
        self._device_subscription_rid: str | None = None
        self._device_query_rid: str | None = None
        self._device_resync_used = False
        self._device_sync_ready = False
        self._device_sync_completed = False
        self._device_resync_task: asyncio.Task[Any] | None = None
        self._device_reconnect = asyncio.Event()
        self._device_transfer_timeout: asyncio.TimerHandle | None = None
        self._device_subscription_error: WorltyAuthenticationError | None = None
        self._last_connection_error: dict[str, Any] | None = None
        self._last_connection_error_stage = self._last_connection_error_at = None

    def connection_diagnostics(self) -> dict[str, Any]:
        """Keep connection observations outside shared state and wire contracts."""
        transport = self._client.connection_diagnostics() if self._client else {}
        return {
            "last_error": self._last_connection_error.copy()
            if self._last_connection_error
            else None,
            "last_error_stage": self._last_connection_error_stage,
            "last_error_at": self._last_connection_error_at,
            "last_received_at": transport.get("last_received_at"),
        }

    def _record_connection_failure(self, stage: str, error: Exception) -> None:
        """Store bounded codes rather than arbitrary exception or hub text."""
        cause = error.__cause__ or error
        detail: dict[str, Any] = {"type": type(error).__name__[:64]}
        if isinstance(error, WorltyPinMismatchError):
            code = "pin_mismatch"
        elif isinstance(error, WorltyIdentityMismatchError):
            code = "identity_mismatch"
        elif isinstance(error, WorltyAuthenticationError):
            code = "authentication_failed"
        elif isinstance(cause, TimeoutError) or (
            isinstance(error, WorltyRequestError) and error.code == "timeout"
        ):
            code = "timeout"
        elif isinstance(error, WorltyRequestError):
            code = (
                error.code
                if error.code in {"invalid_device_transfer", "not_authorized"}
                or re.fullmatch(r"[0-9]{1,5}", error.code)
                else "request_failed"
            )
        elif stage == "device_sync" and isinstance(
            error, (ValueError, TypeError, KeyError)
        ):
            code = "invalid_device_transfer"
        else:
            code = "connection_closed" if stage == "stream" else "connection_failed"
        if isinstance(error, WorltyConnectionError):
            frame = re.fullmatch(
                r"unexpected WebSocket frame: ([0-9]{1,5})", str(error)
            )
            if frame is not None:
                code = "unexpected_websocket_frame"
                detail["frame_type"] = int(frame[1])
        detail["code"] = code
        if cause is not error:
            detail["cause_type"] = type(cause).__name__[:64]
        self._last_connection_error = detail
        self._last_connection_error_stage = stage
        self._last_connection_error_at = None
        with suppress(OSError, OverflowError, ValueError):
            self._last_connection_error_at = datetime.now(UTC).isoformat(
                timespec="seconds"
            )

    async def async_start(self) -> None:
        """Validate stored identity and start one authenticated Device connection."""
        await self._async_load_state()
        configured_client_id = self.entry.data.get(CONF_CLIENT_ID)
        configured_ha_instance_id = self.entry.data.get(CONF_HA_INSTANCE_ID)
        identity = await async_get_client_identity(
            self.hass,
            client_id=(
                configured_client_id if isinstance(configured_client_id, str) else None
            ),
        )
        if (
            configured_client_id != identity.client_id
            or configured_ha_instance_id != identity.ha_instance_id
        ):
            raise WorltyAuthenticationError(
                "stored pairing principal does not match the HA client identity"
            )
        configured_scopes = self._configured_auth_scopes()
        binding_generation = self.entry.data.get(CONF_BINDING_GENERATION)
        if not valid_binding_generation(binding_generation):
            raise WorltyAuthenticationError(
                "stored binding generation is invalid; explicit registration is required"
            )
        session = async_get_clientsession(self.hass)
        self._client = WorltyLocalClient(
            session,
            host=str(self.entry.data[CONF_HOST]),
            port=int(self.entry.data[CONF_PORT]),
            tls_hostname=str(self.entry.data[CONF_TLS_HOSTNAME]),
            expected_pin=str(self.entry.data[CONF_TLS_SPKI_SHA256]),
            expected_device_id=str(self.entry.data[CONF_DEVICE_ID]),
            binding_generation=binding_generation,
            expected_target_id=str(self.entry.data[CONF_TLS_TARGET_ID]),
            identity=identity,
            message_handler=self._async_handle_message,
            requested_scopes=configured_scopes,
        )
        if self.coordinator is None:
            raise WorltyAuthenticationError("coordinator is not registered")
        first_connection = self._first_connection = (
            asyncio.get_running_loop().create_future()
        )
        self._connection_task = self.hass.async_create_background_task(
            self._async_connection_loop(),
            f"worlty-core-{self.entry.entry_id}",
        )
        try:
            async with asyncio.timeout(20):
                await first_connection
        except TimeoutError:
            # The connection loop remains the sole owner of background retries.
            _LOGGER.warning(
                "설정 중 허브에 연결할 수 없습니다. 기존 연결 정보와 기기 상태를 유지합니다"
            )
        except (Exception, asyncio.CancelledError):
            await self.async_stop()
            raise
        finally:
            self._first_connection = None

    async def async_stop(self) -> None:
        """Stop reconnect tasks, listeners, and the local session."""
        self._stop.set()
        self._cancel_device_transfer_timeout()
        if self._first_connection is not None:
            self._first_connection.cancel()
        tasks = self._owned_tasks.copy()
        if self._connection_task:
            tasks.add(self._connection_task)
            self._connection_task = None
        tasks.discard(asyncio.current_task())
        for candidate in tasks:
            candidate.cancel()
        try:
            if self._client is not None:
                await self._client.async_disconnect()
        finally:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._owned_tasks.clear()
            self._set_connected(False)

    def _create_owned_task(
        self,
        target: Coroutine[Any, Any, Any],
        name: str,
    ) -> asyncio.Task[Any]:
        """Track entry tasks so unloading can cancel their side effects."""
        task = self.hass.async_create_task(target, name)
        self._owned_tasks.add(task)
        task.add_done_callback(self._owned_tasks.discard)
        return task

    def add_model_listener(self, listener: ModelListener) -> Callable[[], None]:
        """Subscribe to catalog and state changes."""
        self._listeners.add(listener)

        def unsubscribe() -> None:
            """Remove this model listener."""
            self._listeners.discard(listener)

        return unsubscribe

    def _control_source(self, resource: WorltyResource) -> list[str] | None:
        """Use only a complete integration identity supplied by the verified hub."""
        origin = self.model.devices.get(resource.device_id, {}).get("source", {})
        owner, provider = origin.get("owner"), origin.get("provider_id")
        instance, native = origin.get("instance_id"), origin.get("native_key")
        if not (
            type(owner) is int
            and owner == 0
            and type(provider) is int
            and isinstance(instance, str)
            and isinstance(native, str)
        ):
            return None
        try:
            decoded = base64url_decode(native)
            if (
                str(UUID(instance)) != instance
                or not 1 <= len(decoded) <= 128
                or base64url_encode(decoded) != native
            ):
                return None
        except ValueError:
            return None
        return [
            resource.device_id,
            sha256(json.dumps([owner, provider, instance]).encode()).hexdigest(),
            sha256(decoded).hexdigest(),
        ]

    def _control_source_available(self, resource: WorltyResource) -> bool:
        """An established binding survives only a verified identity or group move."""
        origin = self.model.devices.get(resource.device_id, {}).get("source", {})
        if not resource.matches_origin(origin):
            return False
        bound = self._control_sources.get(resource.entity_id)
        if not bound:
            return True
        source = self._control_source(resource)
        return source is not None and source[1:] == bound[1:]

    def _save_sources(self, updates):
        if updates:
            self._control_sources.update(updates)
            self._store.async_delay_save(lambda: self._stored_state, 1)

    def _source_changes(self, parents):
        """Classify each changed source against the same pre-update parents."""
        model = self.model
        for parent in parents:
            ids = model.children.get(parent)
            if not ids:
                continue
            source = self._control_source(model.entities[next(iter(ids))])
            if not source:
                continue
            device = model.devices[parent]
            candidates = {
                i: self._control_sources.get(i)
                for i in ids
                if not model.uncertain(model.entities[i])
            }
            group = {}
            if (
                self._control_sources
                and device["source"]["provider_id"] == _SERIAL_PROVIDER_ID
            ):
                # A different native ID requires two known, distinct prior parents.
                for member in device["members"]:
                    ident = member.get("eid") if isinstance(member, dict) else None
                    old = candidates.get(ident) if isinstance(ident, str) else None
                    if old and old[1] == source[1] and old[0] != parent:
                        group[ident] = old[0]
            merged = len(set(group.values())) > 1
            for ident, old in candidates.items():
                if old != source:
                    safe = not old or old[1:] == source[1:] or merged and ident in group
                    yield ident, source, safe

    def _remember_control_sources(
        self, change: WorltyModelChange, *, full: bool
    ) -> None:
        """Publish proven bindings as one storage change."""
        model = self.model
        if not (change.catalog or change.updated_devices or full and change.all_ids):
            return
        parents = (
            model.children
            if full
            else change.updated_devices
            | {
                model.entities[k].origin[0]
                for k in change.catalog
                if k in model.entities
            }
        )
        updates = {i: src for i, src, safe in self._source_changes(parents) if safe}
        self._save_sources(updates)

    def control_source_replacements(
        self, resource_id: str | None = None
    ) -> dict[str, list[str]]:
        """Offer confirmation for live actions and events, never sibling sensors."""
        if not self.connected:
            return {}
        model = self.model
        parents = model.children
        if resource_id is not None:
            if resource_id not in model.entities:
                return {}
            parents = [model.entities[resource_id].device_id]
        result = {}
        for ident, source, safe in self._source_changes(parents):
            r = model.entities[ident]
            if safe or not model.resource_available(r):
                continue
            if r.entity_type == 5:
                eligible = self._has_scope("observe") and event_values(r)
            else:
                eligible = (
                    r.platform not in ("sensor", "binary_sensor", None)
                    and self._has_scope("control")
                    and r.writes
                )
            if eligible:
                result[ident] = source
        return result

    def async_confirm_control_source(self, resource_id: str, source: list[str]) -> bool:
        """Bind only the replacement still present at confirmation."""
        current = self.control_source_replacements(resource_id).get(resource_id)
        if not current or current != source:
            return False
        self._save_sources({resource_id: current})
        return True

    async def async_set_state(self, resource_id: str, state: dict[str, Any]) -> None:
        """Preserve the entity write batch and per-item RIDs until confirmation."""
        # Validate state commands before reporting an unavailable target.
        resource = self._control_resource(resource_id, require_available=False)
        try:
            cp = self._device_sync.control_cp(resource, state)
        except ValueError as err:
            raise invalid_control() from err
        await self._async_confirm_control(resource, cp)

    async def async_set_input_value(
        self, resource_id: str, capability_id: int, value: Any
    ) -> None:
        """Use the current descriptor and the confirmed Device control path."""
        resource = self._control_resource(resource_id)
        field = input_capability(resource, capability_id)
        if field is None:
            raise invalid_control()
        try:
            wire_value = field.encode(value, self.hass.config.language)
        except ValueError as err:
            raise invalid_control() from err
        await self._async_confirm_control(
            resource, {str(capability_id): wire_value}, text=field.value_type == 9
        )

    async def async_set_interphone_mode(
        self, resource_id: str, mode: int, enabled: bool
    ) -> None:
        """Select a supported mode or atomically clear only that selection."""
        resource = self._control_resource(resource_id)
        if (
            type(mode) is not int
            or mode not in interphone_modes(resource)
            or type(enabled) is not bool
        ):
            raise invalid_control()
        await self._async_confirm_control(resource, {"26": mode}, clear=not enabled)

    def _control_resource(
        self, resource_id: str, *, require_available: bool = True
    ) -> WorltyResource:
        """Check the active session and resolve a target for service validation."""
        self._require_control()
        resource = self.model.entities.get(resource_id)
        if (
            resource is None
            or require_available
            and not self.model.resource_available(resource)
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="hub_target_unavailable"
            )
        return resource

    def _require_control(self) -> None:
        """Report local control admission failures to Home Assistant."""
        client = self._client
        if not self.connected or client is None or not client.connected:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="hub_disconnected"
            )
        if "control" not in client.granted_scopes:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="hub_control_forbidden"
            )

    def _control_target(self, target, fields):
        """Recheck the original registration and writes at both transport boundaries."""
        current = self.model.entities.get(target.entity_id)
        if not current or current.control_identity is not target.control_identity:
            return None
        if not self.model.resource_available(
            current
        ) or not self._control_source_available(current):
            return None
        for key in fields:
            definition = target.writes.get(key)
            if (
                definition is None
                or current.writes.get(key) is not definition
                or current.overrides.get(key) != definition
                or int(key) not in current.capabilities
            ):
                return None
        return current

    async def _async_confirm_control(
        self, target: WorltyResource, values: dict, *, text=False, clear=False
    ):
        """Issue one command and keep the actual send snapshot for late receipts."""
        sync = self._device_sync
        epoch, generation = sync.epoch, self._control_generation
        resource_id = target.entity_id
        if not self._control_source_available(target):
            key = (
                "hub_control_source_changed"
                if self._control_source(target)
                else "hub_control_source_unknown"
            )
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=key)
        if not self.model.resource_available(target):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="hub_target_unavailable"
            )

        item = {
            "id": resource_id,
            "rid": f"ha-item-{secrets.token_hex(12)}",
            "tx" if text else "cp": values,
        }
        payload = {"it": [item]} if clear else {"op": 131075, "it": [item]}
        before = None

        def before_send():
            nonlocal before
            self._require_control()
            if generation != self._control_generation or epoch != sync.epoch:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="hub_disconnected"
                )
            current = self._control_target(target, values)
            if current is None:
                raise WorltyRequestError("control_target_changed", resource_id)
            before = current

        def accept_result(message):
            """Reject unrelated frames before publishing a receipt or its observations."""
            data = message.get("payload")
            if (
                before is None
                or generation != self._control_generation
                or epoch != sync.epoch
                or not isinstance(data, dict)
                or self._control_target(target, values) is None
            ):
                return False
            result = _control_result(sync, epoch, target, item, before, data)
            if result is None:
                return False
            message["_worlty_result"] = result
            return True

        try:
            client = self._client
            if client is None or not client.connected:
                raise WorltyConnectionError("PAD is not connected")
            response = await client.async_platform_request(
                contract="PadDeviceClearMatch" if clear else "PadDeviceControl",
                timeout=8,
                payload=payload,
                expected_contracts=frozenset({"PadDeviceControlResult"}),
                before_send=before_send,
                accept_result=accept_result,
            )
            result = response.get("_worlty_result")
            if not isinstance(result, _ControlResult):
                raise WorltyRequestError("control_result_mismatch", item["rid"])
            if result.error is not None:
                raise WorltyRequestError(result.error, item["rid"])
        except (
            WorltyRequestError,
            WorltyAuthenticationError,
            WorltyConnectionError,
            OSError,
        ) as err:
            if isinstance(err, WorltyRequestError):
                key = _CONTROL_ERROR_KEYS.get(err.code, "hub_control_failed")
            elif isinstance(err, WorltyAuthenticationError):
                key = "hub_control_forbidden"
            else:
                key = "hub_disconnected"
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key=key
            ) from err

    async def _async_connection_loop(self) -> None:
        """Maintain the authenticated connection and retry expected transport failures."""
        if self._client is None:
            raise RuntimeError("Local client must be initialized before connecting")
        delay = 1
        while not self._stop.is_set():
            stage = "tls_wss"
            self._device_sync_completed = False
            wait_tasks: tuple[asyncio.Task[Any], ...] = ()
            try:
                expected_pin = str(self.entry.data[CONF_TLS_SPKI_SHA256])
                self._client.set_expected_pin(expected_pin)
                await self._client.async_connect()
                stage = "pin_verification"
                if not hmac.compare_digest(
                    self._client.verified_spki_sha256,
                    expected_pin,
                ):
                    raise WorltyConnectionError(
                        "verified PAD pin does not match the paired identity"
                    )
                stage = "device_sync"
                await self._async_full_device_sync()
                if self._device_subscription_error is not None:
                    raise self._device_subscription_error
                # Only the reader can mark a completed transfer ready. Another
                # subscription error may already have followed that transfer.
                if (
                    self._first_connection is not None
                    and not self._first_connection.done()
                ):
                    self._first_connection.set_result(None)
                stage = "stream"
                closed = asyncio.create_task(self._client.async_wait_closed())
                wait_tasks = (closed,)
                while not self._stop.is_set():
                    reconnect = asyncio.create_task(self._device_reconnect.wait())
                    wait_tasks = (closed, reconnect)
                    done, _pending = await asyncio.wait(
                        wait_tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    if self._device_subscription_error is not None:
                        raise self._device_subscription_error
                    if closed in done:
                        await closed
                        if not self._stop.is_set():
                            self._record_connection_failure(
                                stage, WorltyConnectionError("Local channel closed")
                            )
                        break
                    if self._device_reconnect.is_set():
                        break
                    # A complete late baseline can clear a queued recovery signal.
                    # Keep waiting on the same reader in that case.
            except (
                WorltyAuthenticationError,
                WorltyConnectionError,
                WorltyRequestError,
                OSError,
                TimeoutError,
            ) as err:
                if stage == "stream" and err is self._device_subscription_error:
                    stage = "device_sync"
                diagnostic = (
                    self._client.connection_diagnostics()["stage"]
                    if stage == "tls_wss" and self._client
                    else stage
                )
                self._record_connection_failure(diagnostic, err)
                auth = isinstance(err, WorltyAuthenticationError)
                self._set_connected(False, grace=not auth)
                first = self._first_connection
                if first is not None and not first.done():
                    if auth:
                        first.set_exception(err)
                        return
                    first.set_result(None)
                _LOGGER.warning(
                    "허브 연결이 중단됐습니다 (%s): %s", stage, type(err).__name__
                )
                if auth:
                    self.entry.async_start_reauth(self.hass)
                    return
            finally:
                for waiter in wait_tasks:
                    waiter.cancel()
                if wait_tasks:
                    await asyncio.gather(*wait_tasks, return_exceptions=True)
                self._retire_device_stream(reconnect=False)
                if self._device_resync_task is not None:
                    with suppress(asyncio.CancelledError):
                        await self._device_resync_task
                    self._device_resync_task = None
                if self._client is not None:
                    await self._client.async_disconnect()
            if self._device_sync_completed and not self._device_reconnect.is_set():
                delay = 1
            if not self._stop.is_set():
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def _async_full_device_sync(self) -> None:
        """Subscribe to the Device stream and fall back to one full query."""
        self._require_scope("observe")
        client = self._client
        if client is None or not client.connected:
            raise WorltyConnectionError("PAD is not connected")
        self._pause_device_sync()
        self._device_sync_completed = self._device_resync_used = False
        self._device_reconnect = asyncio.Event()
        self._device_subscription_error = None
        rid = self._device_subscription_rid = f"ha-sync-{secrets.token_hex(12)}"
        try:
            await self._async_sync_request(client, rid, query=False)
        except WorltyRequestError as err:
            if err.code not in {
                "timeout",
                "invalid_device_transfer",
                str(LOCAL_FAILED_PRECONDITION),
            }:
                self._retire_device_stream(reconnect=False)
                raise
            if not self._device_sync_ready:
                query = self._reserve_device_query()
                if query:
                    await query
        except (Exception, asyncio.CancelledError):
            self._retire_device_stream(reconnect=False)
            raise

    async def _async_sync_request(self, client, rid, *, query):
        """Apply the same authorization policy to subscription and recovery."""
        request = client.async_query_device if query else client.async_subscribe_device
        try:
            await request(rid)
        except WorltyRequestError as err:
            if err.code in {"not_authorized", str(LOCAL_PERMISSION_DENIED)}:
                raise WorltyAuthenticationError(
                    "Device observation authorization was rejected"
                ) from err
            raise

    async def _async_device_resync(self, client, subscription, reconnect, rid):
        """Use only the reserved query and never revive a retired subscription."""

        def active():
            return (
                self._client is client
                and self._device_reconnect is reconnect
                and self._device_subscription_rid == subscription
                and self._device_query_rid == rid
                and not self._stop.is_set()
            )

        if not active():
            return
        try:
            await self._async_sync_request(client, rid, query=True)
            if not self._device_sync_ready:
                raise WorltyRequestError("invalid_device_transfer", rid)
        except (
            WorltyRequestError,
            WorltyConnectionError,
            WorltyAuthenticationError,
        ) as err:
            if not active() or self._device_sync_ready:
                return
            self._record_connection_failure("device_sync", err)
            if isinstance(err, WorltyAuthenticationError):
                self._device_subscription_error = err
                self._retire_device_stream()
            else:
                # Only the query failed. The live subscription can still deliver a
                # full baseline before the connection owner consumes this signal.
                self._device_query_rid = None
                self._device_sync.abort()
                reconnect.set()

    def _cancel_device_transfer_timeout(self) -> None:
        """Revoke the current transfer deadline."""
        if self._device_transfer_timeout is not None:
            self._device_transfer_timeout.cancel()
            self._device_transfer_timeout = None

    def _arm_device_transfer_timeout(self) -> None:
        """Only a live subscription can own a recovery deadline."""
        if (
            not self._device_sync_completed
            or self._device_query_rid
            or self._device_transfer_timeout
        ):
            return
        client, subscription, reconnect = (
            self._client,
            self._device_subscription_rid,
            self._device_reconnect,
        )

        def expire():
            if (
                self._device_transfer_timeout is timer
                and self._client is client
                and self._device_subscription_rid == subscription
                and self._device_reconnect is reconnect
                and not self._stop.is_set()
                and not self._device_query_rid
            ):
                self._record_connection_failure(
                    "device_sync", WorltyRequestError("timeout")
                )
                self._recover_device_transfer()

        timer = self._device_transfer_timeout = asyncio.get_running_loop().call_later(
            _DEVICE_TRANSFER_TIMEOUT, expire
        )

    def _pause_device_sync(self) -> None:
        """Block control immediately while retaining the presentation grace period."""
        self._cancel_device_transfer_timeout()
        self._device_sync.abort()
        self._device_sync_ready = False
        self._set_connected(False)

    def _recover_device_transfer(self) -> None:
        """Let the reader continue while a recovery query waits for its result."""
        if query := self._reserve_device_query():
            self._device_resync_task = self._create_owned_task(
                query, f"{DOMAIN}-device-resync"
            )

    def _reserve_device_query(self):
        """Reserve a RID before the reader can deliver another subscription page."""
        if self._device_query_rid or self._stop.is_set():
            return
        self._pause_device_sync()
        client = self._client
        if self._device_resync_used or not client or not client.connected:
            self._device_reconnect.set()
            return
        self._device_resync_used = True
        rid = self._device_query_rid = f"ha-resync-{secrets.token_hex(12)}"
        return self._async_device_resync(
            client, self._device_subscription_rid, self._device_reconnect, rid
        )

    def _retire_device_stream(
        self, *, reconnect: bool = True, cancel_query: bool = True
    ) -> None:
        """Stop both request lifetimes before a late page can restore readiness."""
        self._pause_device_sync()
        self._device_subscription_rid = self._device_query_rid = None
        task = self._device_resync_task
        if (
            cancel_query
            and task is not None
            and task is not asyncio.current_task()
            and not task.done()
        ):
            task.cancel()
        if reconnect:
            self._device_reconnect.set()

    def _handle_subscription_error(self, message: dict[str, Any]) -> bool | None:
        """Preserve a recoverable subscription or hand reconnect to its owner."""
        if (
            self._device_subscription_rid is None
            or message.get("request_id") != self._device_subscription_rid
        ):
            return None
        code = message.get("code")
        retryable = message.get("retryable")
        previous = self._last_connection_error
        previous_stage = self._last_connection_error_stage
        self._record_connection_failure(
            "device_sync",
            WorltyRequestError(str(message.get("code", "local_api_error"))),
        )
        if isinstance(retryable, bool):
            self._last_connection_error["retryable"] = retryable
        if previous_stage != "device_sync" or previous != self._last_connection_error:
            _LOGGER.warning(
                "허브의 상태 동기화 중 오류가 발생했습니다 (코드: %s)",
                self._last_connection_error["code"],
            )
        denied = code == "not_authorized" or (
            type(code) is int and code == LOCAL_PERMISSION_DENIED
        )
        resnapshot = type(code) is int and code == LOCAL_RESNAPSHOT_REQUIRED
        recoverable = (
            resnapshot
            or retryable is True
            or (self._device_sync_completed and code == LOCAL_FAILED_PRECONDITION)
        )
        if (
            recoverable
            and not denied
            and code != LOCAL_SNAPSHOT_TOO_LARGE
            and self._device_query_rid is None
        ):
            if resnapshot:
                self._device_sync.abort()
                self._device_sync_ready = False
            self._set_connected(False)
            self._arm_device_transfer_timeout()
            return True
        if self._device_sync_completed or self._device_query_rid is not None:
            if denied and retryable is not True:
                self._device_subscription_error = WorltyAuthenticationError(
                    "Device observation authorization was rejected"
                )
            self._retire_device_stream()
        return None

    def _handle_sync_page(self, message: dict[str, Any]) -> bool | None:
        """Commit the query and queued subscription pages before reopening control."""
        rid = message.get("rid")
        query = self._device_query_rid
        if (
            self._stop.is_set()
            or rid is None
            or rid not in (query, self._device_subscription_rid)
        ):
            return None
        try:
            payload = message["payload"]
            if query is not None and rid != query:
                self._device_sync.defer_subscription(payload)
                return None
            for page, size in self._device_sync.pages(payload, query):
                if not self._device_sync_ready and (
                    not isinstance(page, dict) or page.get("sm") != 1
                ):
                    raise ValueError("Device epoch requires a full baseline")
                if query is not None and page.get("ep") != payload.get("ep"):
                    # A different epoch cannot safely be ordered against this cut.
                    raise ValueError(
                        "Device transfer identity changed before completion"
                    )
                previous_epoch = self._device_sync.epoch
                change = self._device_sync.accept(page, queued_size=size)
                if page["sm"] == 1 and page["ep"] != previous_epoch:
                    self._device_sync_ready = False
                    self._set_connected(False)
                if change is None:
                    continue
                self._cancel_device_transfer_timeout()
                if page["sm"] == 1:
                    self._device_sync_ready = True
                    self._device_sync_completed = True
                self._publish_device_change(change, full=page["sm"] == 1)
        except (ValueError, TypeError, KeyError) as err:
            self._record_connection_failure("device_sync", err)
            if query is not None:
                # A malformed query page settles its own waiter through the client.
                self._retire_device_stream(cancel_query=rid != query)
            elif self._device_sync_completed:
                self._recover_device_transfer()
            raise
        if query is not None and payload["fin"]:
            self._device_query_rid = None
        if change is None:
            # A deferred subscription may itself span pages. Complete the
            # query waiter, but hold control until that transfer finishes.
            self._arm_device_transfer_timeout()
            return query is not None and payload["fin"]
        if page["sm"] == 1 or query is not None or self._device_resync_used:
            self._device_resync_used = False
            self._device_reconnect.clear()
        if (
            self._device_sync_ready
            and not self._stop.is_set()
            and self._client is not None
            and self._client.connected
        ):
            self._set_connected(True)
        return True

    async def _async_handle_message(self, message: dict[str, Any]) -> bool | None:
        """Route inbound messages without awaiting reconnect on the reader task."""
        if message.get("t") == "error":
            return self._handle_subscription_error(message)
        if message.get("t") != "platform_update":
            return None
        if message.get("contract") == "PadDeviceSyncPage":
            return self._handle_sync_page(message)
        if message.get("contract") == "PadDeviceControlResult":
            result = message.get("_worlty_result")
            if not isinstance(result, _ControlResult):
                return False
            if result.row is not None:
                # A valid late observation may update HA without completing a waiter.
                self._publish_device_change(
                    self._device_sync.observe(result.epoch, result.row)
                )
            return result.valid
        return None

    def _publish_device_change(self, change: WorltyModelChange, *, full: bool = False):
        """Notify immediately and reconcile only catalog changes after this callback."""
        self._remember_control_sources(change, full=full)
        if full or change.catalog or change.removed_devices:
            self._create_owned_task(
                self._async_reconcile_registry(change, full=full), f"{DOMAIN}-reconcile"
            )
        if change.updated_devices:
            try:
                self._sync_device_registry_metadata(change)
            except (HomeAssistantError, ValueError, TypeError, KeyError):
                _LOGGER.exception(
                    "Registry presentation failed; Device records remain committed"
                )
        if change.all_ids or change.updated_devices or change.removed_devices:
            self._notify(change)

    def _set_connected(self, connected: bool, *, grace: bool = True) -> None:
        """Record the connection and update what the entities may present.

        A lost connection keeps the last values for the grace period.
        A rejected identity or an unloaded entry does not get that period.
        """
        if self.connected and not connected:
            self._control_generation += 1
        self.connected = connected
        if connected or not grace or self._stop.is_set():
            if self._grace_timer is not None:
                self._grace_timer.cancel()
                self._grace_timer = None
            self._present(connected)
        elif self.presenting and self._grace_timer is None:
            self._grace_timer = self.hass.loop.call_later(
                _CONNECTION_GRACE_SECONDS, self._grace_expired
            )

    def _grace_expired(self) -> None:
        """Mark entities unavailable after a disconnection outlasts the grace."""
        self._grace_timer = None
        self._present(False)

    def _present(self, presenting: bool) -> None:
        """Notify listeners when the availability of all entities changes."""
        if self.presenting == presenting:
            return
        self.presenting = presenting
        self._notify(WorltyModelChange(all_ids=frozenset(self.model.entities)))

    def _notify(self, change: WorltyModelChange) -> None:
        """Notify each listener while isolating expected presentation failures."""
        for listener in tuple(self._listeners):
            try:
                listener(change)
            except (HomeAssistantError, ValueError, TypeError, KeyError):
                _LOGGER.exception(
                    "Entity presentation failed; continuing other listeners"
                )

    def _require_scope(self, scope: str) -> None:
        """Reject operations outside the granted session scopes."""
        if not self._has_scope(scope):
            raise WorltyRequestError("not_authorized", scope)

    def _has_scope(self, scope: str) -> bool:
        """Check whether the connected client holds the requested scope."""
        client = self._client
        return (
            client is not None and client.connected and scope in client.granted_scopes
        )

    def _configured_auth_scopes(self) -> tuple[str, ...]:
        """Validate the stored scope names before opening a session."""
        value = self.entry.data.get(CONF_AUTH_SCOPES)
        if not isinstance(value, list) or any(
            not isinstance(scope, str) for scope in value
        ):
            raise WorltyAuthenticationError("stored pairing scopes are invalid")
        configured = set(value)
        if (
            not configured
            or "observe" not in configured
            or len(configured) != len(value)
            or not configured.issubset(LOCAL_API_SCOPES)
        ):
            raise WorltyAuthenticationError("stored pairing scopes are invalid")
        return tuple(scope for scope in LOCAL_API_SCOPES if scope in configured)

    def _device_details(self, device_id, *, create=False):
        """Use defaults for new devices only. Preserve existing optional labels."""
        metadata = self.model.devices[device_id]
        source = metadata.get("source") or {}
        details = {
            "name": device_display_name(metadata, device_id, self.hass.config.language)
        }
        for key, default in (("manufacturer", "Worlty"), ("model", "월티 허브")):
            value = source.get(key)
            if isinstance(value, str) and value:
                details[key] = value
            elif create:
                details[key] = default
        return details

    def _sync_device_registry_metadata(self, change: WorltyModelChange) -> None:
        registry = dr.async_get(self.hass)
        pad = self.entry.data[CONF_DEVICE_ID]
        for ident in change.updated_devices:
            entry = registry.async_get_device_by_identifier(
                (DOMAIN, f"{pad}:{ident}"), self.entry.entry_id
            )
            if entry and entry.config_entry_id == self.entry.entry_id:
                updates = {
                    k: v
                    for k, v in self._device_details(ident).items()
                    if getattr(entry, k) != v
                }
                if updates:
                    registry.async_update_device(entry.id, **updates)

    def _owned_id(self, identifier, *, entity=False):
        """Parse only canonical registry IDs belonging to this hub."""
        prefix = f"{self.entry.data[CONF_DEVICE_ID]}:"
        if not identifier.startswith(prefix):
            return None
        ident, sep, cap = identifier[len(prefix) :].partition(":cp:")
        if sep:
            if not entity:
                return None
            special = cap in ("50:action", "26:mode:1", "26:mode:2", "26:mode:3")
            if not special and (
                not re.fullmatch(r"[1-9][0-9]{0,4}", cap) or int(cap) > 65535
            ):
                return None
        try:
            return ident if str(UUID(ident)) == ident else None
        except ValueError:
            return None

    async def _async_reconcile_registry(self, change, *, full):
        """Recheck the live projection before removing, moving or pruning HA entries."""
        await asyncio.sleep(0)
        pad, owner = str(self.entry.data[CONF_DEVICE_ID]), self.entry.entry_id
        devices, entities = dr.async_get(self.hass), er.async_get(self.hass)
        prune = set(change.removed_devices)
        if full:
            for entry in dr.async_entries_for_config_entry(devices, owner):
                for namespace, key in entry.identifiers:
                    if namespace == DOMAIN and (ident := self._owned_id(key)):
                        prune.add(ident)
        if full or change.catalog:
            platforms = {}
            for entry in tuple(er.async_entries_for_config_entry(entities, owner)):
                if entry.platform != DOMAIN:
                    continue
                ident = self._owned_id(entry.unique_id, entity=True)
                if not ident or not full and ident not in change.catalog:
                    continue
                resource = self.model.entities.get(ident)
                if resource and ident not in platforms:
                    platforms[ident] = projected_entity_ids(pad, resource)
                domain = platforms.get(ident, {}).get(entry.unique_id)
                if domain != entry.entity_id.partition(".")[0]:
                    entities.async_remove(entry.entity_id)
                elif resource and (
                    former := self._reparent_registry_entity(entry, resource)
                ):
                    prune.add(former)
        if prune:
            # HA may finish detaching an entity on the next event loop turn.
            await asyncio.sleep(0)
        for ident in prune - self.model.devices.keys():
            key = (DOMAIN, f"{pad}:{ident}")
            entry = devices.async_get_device_by_identifier(key, owner)
            if (
                entry
                and entry.config_entry_id == owner
                and entry.identifiers == {key}
                and not er.async_entries_for_device(
                    entities, entry.id, include_disabled_entities=True
                )
            ):
                devices.async_remove_device(entry.id)

    def _reparent_registry_entity(
        self, entry: er.RegistryEntry, resource: WorltyResource
    ) -> str | None:
        """Reassociate an existing entity with a Device owned by this hub."""
        metadata = self.model.devices.get(resource.device_id)
        if metadata is None:
            return None
        pad_id = str(self.entry.data[CONF_DEVICE_ID])
        owner = self.entry.entry_id
        registry = dr.async_get(self.hass)
        identifier = (DOMAIN, f"{pad_id}:{resource.device_id}")
        target = registry.async_get_device_by_identifier(identifier, owner)
        if target is None:
            hub = registry.async_get_device_by_identifier((DOMAIN, pad_id), owner)
            target = registry.async_get_or_create(
                config_entry_id=owner,
                identifiers={identifier},
                **self._device_details(resource.device_id, create=True),
                **(
                    {"via_device_id": hub.id}
                    if hub is not None and hub.config_entry_id == owner
                    else {}
                ),
            )
        if (
            target.config_entry_id != owner
            or identifier not in target.identifiers
            or target.id == entry.device_id
        ):
            return None
        previous = (
            registry.async_get(entry.device_id) if entry.device_id is not None else None
        )
        er.async_get(self.hass).async_update_entity(
            entry.entity_id, device_id=target.id
        )
        if (
            previous is None
            or previous.config_entry_id != owner
            or len(previous.identifiers) != 1
        ):
            return None
        namespace, identifier = next(iter(previous.identifiers))
        return self._owned_id(identifier) if namespace == DOMAIN else None

    async def _async_load_state(self) -> None:
        """Preserve inactive stored values without interpreting them or issuing IDs."""
        try:
            self._stored_state = restore_stored_state(await self._store.async_load())
            sources = self._stored_state.setdefault("control_sources", {})
            if not isinstance(sources, dict) or any(
                not isinstance(source, list)
                or len(source) != 3
                or any(not isinstance(field, str) or not field for field in source)
                for source in sources.values()
            ):
                raise CoreStateError()
            self._control_sources = sources
        except CoreStateError as err:
            raise WorltyAuthenticationError("stored Core state is corrupt") from err
