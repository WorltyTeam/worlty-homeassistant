"""HA display model for hub devices and state."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .input import input_capabilities, interphone_modes
from .wdp.generated_external_platform import CAPABILITY_BY_ID, LOCALIZATION_REGISTRY

_EVENT_DOMAINS = {
    item["enumDomainId"]: {value["value"] for value in item["values"]}
    for item in LOCALIZATION_REGISTRY["enumDomains"]
    if item["enumDomainId"] in CAPABILITY_BY_ID[17]["enumDomainIds"]
}
_DEFAULT_EVENT_DOMAIN = {1: 2, 2: 3, 3: 4, 4: 40}


ENTITY_PLATFORM_BY_TYPE = {
    1: "binary_sensor",
    2: "sensor",
    3: "light",
    4: "switch",
    5: "event",
    6: "fan",
    7: "input",
    8: "climate",
    9: "cover",
}


@dataclass(frozen=True, slots=True)
class DeviceRecord:
    """Committed wire row or deletion, with independent partial observation revisions."""

    revision: int = -1
    row: dict[str, Any] | None = None
    versions: dict[str, int] = field(default_factory=dict)
    removed_at: int = -1
    uncertain: bool = False


@dataclass(slots=True)
class WorltyResource:
    """Entity record with separate metadata and state sections."""

    entity_id: str
    metadata: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    observation: DeviceRecord = field(default_factory=DeviceRecord, repr=False)
    last_heat_on_revision: int = 0
    levels: range | tuple[int, ...] | None = None
    revoked: dict[str, int] = field(default_factory=dict, repr=False, compare=False)
    readable: frozenset[str] = frozenset()
    unreadable: frozenset[str] = frozenset()
    # Survives state/label updates, but not removal or a physical source change.
    projections: tuple = ()
    origin: tuple = field(default=(), repr=False, compare=False)
    control_identity: object = field(default_factory=object, repr=False, compare=False)

    writes: dict[str, dict[str, Any]] = field(
        default_factory=dict, repr=False, compare=False
    )

    @staticmethod
    def light_levels(descriptor: dict[str, Any]) -> range | tuple[int, ...]:
        """Use the same positive grid for projecting, writing and comparing levels."""
        minimum = descriptor.get("mn", 0)
        maximum = descriptor.get("mx")
        step = descriptor.get("st", 1)
        if (
            descriptor.get("vt", 2) != 2
            or any(
                type(n) is not int and not (type(n) is float and n.is_integer())
                for n in (minimum, maximum, step)
            )
            or minimum < 0
            or step <= 0
            or maximum < minimum
        ):
            return ()
        grid = range(int(minimum or step), int(maximum) + 1, int(step))
        try:
            size = len(grid)
        except OverflowError:
            return ()
        choices = descriptor.get("ev")
        if not isinstance(choices, list):
            return grid
        allowed = tuple(sorted({v for v in choices if type(v) is int and v in grid}))
        return grid if len(allowed) == size else allowed

    def identity(self, parent, native):
        """Use the same target identity when committing or checking a direct edit."""
        return (parent, self.entity_type, self.entity_class, self.is_gas_valve, *native)

    def matches_origin(self, source):
        """Reject any direct metadata or device edit affecting identity."""
        if not isinstance(source, dict):
            return False
        native = (
            source.get(k) for k in ("owner", "provider_id", "instance_id", "native_key")
        )
        return self.origin == self.identity(self.device_id, native)

    def writable(self, capability: int) -> bool:
        """Check both membership and current access."""
        return capability in self.capabilities and bool(
            self.overrides.get(str(capability), {}).get("ac", 0) & 2
        )

    def options(self, capability: int, *, write=True):
        """Use only declared enumeration choices with the requested access."""
        if not (
            self.writable(capability) if write else capability in self.capabilities
        ):
            return ()
        descriptor = self.overrides.get(str(capability), {})
        values = descriptor.get("ev")
        return values if descriptor.get("vt") == 3 and isinstance(values, list) else ()

    def supports_power(self, enabled: bool) -> bool:
        """Check the requested direction against the current power descriptor."""
        power = self.overrides.get("1", {})
        return (
            self.writable(1)
            and power.get("vt", 1) == 1
            and int(enabled) in power.get("ev", (0, 1))
        )

    @property
    def power(self):
        """Return observed actuator power without assuming an initial state."""
        value = self.state.get("v")
        return bool(value) if isinstance(value, (bool, int, float)) else None

    @property
    def metadata_revision(self):
        """Return the revision of the displayed definition."""
        return self.metadata.get("rv", 0)

    @property
    def state_revision(self):
        """Return the latest observed field or complete state revision."""
        record = self.observation
        if record.row is None:
            return 0
        return max([record.row.get("rv", 0), *record.versions.values()])

    @property
    def revision(self) -> int:
        """Return the larger revision without merging metadata and state streams."""
        return max(self.metadata_revision, self.state_revision)

    @property
    def device_id(self) -> str:
        """Return the parent device ID from metadata."""
        return str(self.metadata.get("device_id", ""))

    @property
    def entity_type(self) -> int:
        """Return the entity type ID from metadata."""
        value = self.metadata.get("tp")
        return value if type(value) is int else 0

    @property
    def entity_class(self) -> int:
        """Return the entity class ID from metadata."""
        value = self.metadata.get("cls")
        return value if type(value) is int else 0

    @property
    def capabilities(self) -> tuple[int, ...]:
        """Return integer capability IDs declared in metadata."""
        values = self.metadata.get("cp", ())
        return (
            tuple(v for v in values if type(v) is int)
            if isinstance(values, list)
            else ()
        )

    @property
    def overrides(self) -> dict[str, dict[str, Any]]:
        """Return capability descriptors specified for this resource."""
        value = self.metadata.get("co")
        return value if isinstance(value, dict) else {}

    @property
    def is_gas_valve(self) -> bool:
        """Identify the hub's close-only gas switch."""
        return (
            self.entity_type == 4
            and self.metadata.get("name_key") == "entity.switch.gas_valve"
        )

    @property
    def platform(self) -> str | None:
        """Return the HA platform for the resource type."""
        return ENTITY_PLATFORM_BY_TYPE.get(self.entity_type)

    @property
    def enabled(self) -> bool:
        """Check whether the resource is enabled."""
        return bool(self.metadata.get("enabled", True))

    @property
    def visible(self) -> bool:
        """Check whether the resource is marked visible."""
        return self.metadata.get("visibility", "visible") == "visible"


def event_values(resource: WorltyResource) -> set[int]:
    """Return declared event codes that can actually trigger on this entity."""
    descriptor = resource.overrides.get("17", {})
    if not descriptor.get("ac", 0) & 1 or descriptor.get("vt") not in (3, 8):
        return set()
    default = _DEFAULT_EVENT_DOMAIN.get(resource.entity_class)
    domain = descriptor.get("ed", default or 1)
    if resource.entity_class == 0:
        if domain not in (1, 26, 27):
            return set()
    elif default is None or domain != default:
        return set()
    allowed = _EVENT_DOMAINS.get(domain, set()).copy()
    choices = descriptor.get("ev")
    if choices is not None:
        allowed.intersection_update(choices)
    if domain in (1, 3, 4, 26, 27):
        allowed.discard(0)
    return allowed


def provider_entity_unique_id(
    *,
    pad_id: str,
    resource_id: str,
    capability_id: int | None = None,
    mode: int | None = None,
    action: bool = False,
) -> str:
    """Build an HA registry ID from the immutable hub resource UUID."""
    suffix = "" if capability_id is None else f":cp:{capability_id}"
    if mode is not None:
        suffix += f":mode:{mode}"
    if action:
        suffix += ":action"
    return f"{pad_id}:{resource_id}{suffix}"


def projections(resource: WorltyResource, inputs=None):
    """Yield HA domain, capability and mode once for each public entity."""
    if not resource.visible or not resource.enabled or not resource.platform:
        return
    if resource.entity_type != 7:
        yield resource.platform, None, None
    if resource.is_gas_valve:
        yield "valve", 1, None
    if inputs is None:
        inputs = input_capabilities(resource)
    for cap, control in inputs.items():
        if control.platform:
            yield control.platform, cap, None
            if cap == 50:
                yield "button", cap, None
    for mode in interphone_modes(resource):
        yield "switch", 26, mode


def projected_entity_ids(pad_id: str, resource: WorltyResource) -> dict[str, str]:
    """Use exactly the same registrations for cleanup and device moves."""
    return {
        provider_entity_unique_id(
            pad_id=pad_id,
            resource_id=resource.entity_id,
            capability_id=cap,
            mode=mode,
            action=domain == "button",
        ): domain
        for domain, cap, mode in resource.projections
    }


@dataclass(frozen=True, slots=True)
class WorltyModelChange:
    """Catalog changes require registration checks. Observations only refresh state."""

    catalog: frozenset[str] = frozenset()
    all_ids: frozenset[str] = frozenset()
    updated_devices: frozenset[str] = frozenset()
    removed_devices: frozenset[str] = frozenset()
    events: frozenset[str] = frozenset()


class WorltyModel:
    """Store complete Device data for HA display.

    DeviceSyncReceiver owns reception and validation.
    """

    def __init__(self) -> None:
        """Index the committed records and their HA projections."""
        self.entities: dict[str, WorltyResource] = {}
        self.devices: dict[str, dict[str, Any]] = {}
        self.records: dict[tuple[str, str], DeviceRecord] = {}
        self.children: dict[str, set[str]] = {}

    def apply_catalog(self, entities, devices, reset):
        """Rebuild ownership on reset but only notify HA about changed registrations."""
        previous = self.entities
        catalog = previous.keys() - entities.keys() if reset else set()
        removed = self.devices.keys() - devices.keys() if reset else set()
        recheck = {i for i, row in devices.items() if row and i not in self.devices}
        removed.update(i for i, row in devices.items() if row is None)
        if reset:
            recheck.update(removed.intersection(self.devices))
            self.entities, self.children, self.devices = {}, {}, {}
        self.devices.update(devices)
        for key in removed:
            self.devices.pop(key, None)

        for ident, current in entities.items():
            old = previous.get(ident)
            src = old.origin[0] if old else None
            dst = current.origin[0] if current else None
            if old and not reset and src != dst:
                siblings = self.children[src]
                siblings.remove(ident)
                if not siblings:
                    del self.children[src]
            if current is None:
                self.entities.pop(ident, None)
                catalog.add(ident)
                continue
            self.entities[ident] = current
            if reset or src != dst:
                self.children.setdefault(dst, set()).add(ident)
            if (
                not old
                or src != dst
                or dst in recheck
                or old.projections != current.projections
            ):
                catalog.add(ident)
        return catalog, removed

    def uncertain(self, resource, records=None):
        """Use the same four records before and after a transfer is published."""
        records = self.records if records is None else records
        ident = resource.entity_id
        parent = resource.origin[0] if resource.origin else resource.device_id
        return any(
            (rec := records.get(key)) and rec.uncertain
            for key in (("me", ident), ("se", ident), ("md", parent), ("sd", parent))
        )

    def resource_available(self, resource: WorltyResource, records=None) -> bool:
        """Only an explicit integer status of 4 makes an enabled device unavailable."""
        records = self.records if records is None else records
        if not resource.enabled or not resource.visible:
            return False
        if self.uncertain(resource, records):
            return False
        parent = resource.device_id
        if not parent:
            return resource.state.get("availability") not in {"offline", "unavailable"}
        device = records.get(("md", parent))
        if not device or not device.row or device.row.get("en") is not True:
            return False
        status = records.get(("sd", parent))
        av = status.row.get("av") if status and status.row else None
        return not (type(av) is int and av == 4)
