"""Consistent display names for multiple hubs in one HA installation."""

from __future__ import annotations

import re
from collections.abc import Mapping

from .const import CONF_PAD_NAME, CONF_TLS_TARGET_ID
from .display_name import contentful_name, default_name_with_suffix
from .wdp.generated_external_platform import BLE_SERVICE_NAME, LOCALIZATION_REGISTRY

_LOCALIZED_KEYS = {
    str(item["key"]): item["labels"]
    for item in LOCALIZATION_REGISTRY.get("entries", ())
}
INTERPHONE_TIME_KEYS = frozenset(
    {
        "entity.setting.interphone.open_wait",
        "entity.setting.interphone.auto_open_duration",
        "entity.setting.interphone.reject_window",
    }
)
_INTERPHONE_ENTRANCES = {
    "home": {"ko": "세대현관", "en": "Home entrance"},
    "apartment": {"ko": "공동현관", "en": "Building entrance"},
}


def interphone_time_name(metadata: Mapping[str, object], name: str) -> str:
    """Qualify generic time labels while preserving aliases and complete names."""
    key = metadata.get("name_key")
    entrance = metadata.get("interphone_entrance")
    if (
        not isinstance(key, str)
        or key not in INTERPHONE_TIME_KEYS
        or not isinstance(entrance, str)
        or entrance not in _INTERPHONE_ENTRANCES
        or contentful_name(metadata.get("name")) is not None
        or metadata.get("name_suffix")
    ):
        return name
    defaults = _LOCALIZED_KEYS.get(key, {})
    for language, prefix in _INTERPHONE_ENTRANCES[entrance].items():
        if name == defaults.get(language):
            return f"{prefix} {name}"
    return name


def device_display_name(
    metadata: Mapping[str, object], device_id: str, locale: str
) -> str:
    """Preserve an alias or append the literal suffix to the translated name."""
    name = contentful_name(metadata.get("name"))
    if name is not None:
        return name
    labels = _LOCALIZED_KEYS.get(str(metadata.get("name_key", "")), {})
    name = str(labels.get(locale) or labels.get("en") or device_id)
    return default_name_with_suffix(name, metadata.get("name_suffix"))


def default_pad_name(target_id: str) -> str:
    """Apply the same WDP BLE default naming rule as the hub SYS component."""
    if not re.fullmatch(r"[0-9A-F]{12}", target_id):
        raise ValueError(
            "verified hardware target ID required for the PAD default name"
        )
    policy = BLE_SERVICE_NAME
    return policy["prefix"] + target_id[-2 * policy["suffixBytes"] :].lower()


def config_entry_title(pad_name: str, pad_id: str) -> str:
    """Return the trimmed hub name without appending identifiers."""
    name = pad_name.strip()
    return name


def configured_pad_name(
    data: Mapping[str, object],
    *,
    title: str,
    pad_id: str,
) -> str:
    """Use the configured display name without appending identifiers."""
    if title.strip():
        return title.strip()
    configured = data.get(CONF_PAD_NAME)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return default_pad_name(str(data.get(CONF_TLS_TARGET_ID, "")))


def parent_device_name(pad_name: str, pad_id: str) -> str:
    """Return the parent hub's display name."""
    name = pad_name.strip()
    return name


# Only known factory labels may be replaced by the device's name. Never strip
# arbitrary words from a user alias, or assume that a channel number is a room.
_PRIMARY = {
    (
        "device.air_conditioner",
        "climate",
        2,
    ): r"(?:에어컨|Air conditioner)(?: [0-9]+)?(?: 운전| Operation)?",
    (
        "device.binary.motion",
        "binary_sensor",
        16,
    ): r"(?:동작 감지|Motion detection)(?: [0-9]+)?",
    ("device.light.all_off", "switch", 8): r"일괄소등|All lights off",
}
_CHANNEL = re.compile(
    r"(?:디밍 조명|조명|콘센트|Light|Dimmable light|Outlet(?: power)?) (?:([0-9]+)-)?([0-9]+)"
)
_GROUP = re.compile(
    r"(?:전체 조명|조명 그룹|콘센트 그룹|콘센트|Light group|Outlet group|Outlet power)(?: [0-9]+)?"
)


def hub_entity_name(
    resource, device, domain: str | None, label: str, locale: str
) -> str | None:
    """Return HA's feature label, or None when the device itself is the control."""
    meta = resource.metadata
    if not device or contentful_name(meta.get("name")):
        return label
    lang = locale.lower().replace("_", "-").split("-")[0]
    ko = lang == "ko"
    parent = device.get("name_key")
    if parent == "device.air_conditioner.indoor_unit":
        parent = "device.air_conditioner"
    key = meta.get("name_key")
    name = device_display_name(device, resource.device_id, locale)
    main = _PRIMARY.get((parent, domain, resource.entity_class))
    if main and (label == name or re.fullmatch(main, label)):
        return None

    if parent == "device.air_conditioner":
        if main and label in (name + " 운전", name + " Operation"):
            return None
        if domain in ("sensor", "binary_sensor", "switch"):
            feature = _LOCALIZED_KEYS.get(key, {}).get("ko" if ko else "en")
            tail = re.sub(
                r"^(?:에어컨|Air conditioner)(?: [0-9]+)? ",
                "",
                label.removeprefix(name + " "),
            )
            if feature and tail.casefold() == feature.casefold():
                if key == "entity.binary.air_conditioner.device_fault":
                    return "오류" if ko else "Fault"
                return feature
    if parent == "device.boiler" and domain == "climate" and resource.entity_class == 1:
        suffix = meta.get("name_suffix")
        if key == "entity.climate.boiler.group" and label in (
            "보일러 전체",
            "Boilers",
            "All boilers",
        ):
            return "전체 난방" if ko else "All heating"
        if (
            key == "entity.climate.boiler"
            and suffix
            and label in (f"보일러 {suffix}", f"Boiler {suffix}")
        ):
            if suffix.isdecimal():
                return f"{suffix}번 난방" if ko else f"Heating {suffix}"
            return f"{suffix} 난방" if ko else f"{suffix} heating"
    if parent == "device.interphone":
        for side, names in _INTERPHONE_ENTRANCES.items():
            if (
                domain == "event"
                and key == f"entity.event.interphone.{side}.event"
                and label
                in (
                    names["ko"] + " 상태",
                    names["en"] + " event",
                )
            ):
                return names["ko"] + " 이벤트" if ko else names["en"] + " event"
            if (
                domain == "binary_sensor"
                and key == f"entity.interphone.{side}.call_state"
                and label
                in (
                    names["ko"] + " 호출 상태",
                    names["en"] + " call state",
                    names["en"] + " call sensor",
                )
            ):
                return names["ko"] + " 호출" if ko else names["en"] + " call"
    if (
        parent == "device.gas.valve"
        and resource.is_gas_valve
        and (
            label == name or re.fullmatch(r"(?:가스밸브|Gas valve)(?: [0-9]+)?", label)
        )
    ):
        return None if domain == "valve" else ("스위치" if ko else "Switch")
    if parent in ("device.elevator", "device.elevator.entrance", "device.elevator.uss"):
        if (
            domain == "switch"
            and resource.entity_class == 6
            and label
            in (
                "엘리베이터 호출",
                "현관 엘리베이터 호출",
                "Elevator call",
                "Call elevator",
                "Entrance switch elevator call",
            )
        ):
            return "호출" if ko else "Call"
        if domain == "event" and label in (
            "엘리베이터 상태",
            "현관 엘리베이터 상태",
            "Elevator status",
            "Entrance switch elevator status",
        ):
            return "운행 이벤트" if ko else "Travel event"
        if domain == "sensor" and label in (
            "엘리베이터 층수",
            "현관 엘리베이터 층수",
            "Elevator floor",
            "Entrance switch elevator floor",
        ):
            return "현재 층" if ko else "Current floor"
        if domain == "binary_sensor" and label in (
            "엘리베이터 도착",
            "현관 엘리베이터 도착",
            "Elevator arrival",
        ):
            return "도착" if ko else "Arrival"
    if (
        parent == "device.ventilation"
        and domain == "fan"
        and label in (name, "환기장치", "Ventilation")
    ):
        return None
    light = domain == "light" and parent in (
        "device.light",
        "device.light.group",
        "device.light.dimmer",
    )
    outlet = domain == "switch" and parent in ("device.outlet", "device.outlet.group")
    if not (light or outlet):
        return label
    grouped = parent.endswith(".group")
    if key in (
        "entity.light.group",
        "entity.switch.outlet_group",
        "entity.switch.outlet_power",
    ) and (label == name or _GROUP.fullmatch(label)):
        if grouped or key != "entity.switch.outlet_power":
            return "전체" if ko else "All"
        return None
    if key in (
        "entity.light.default",
        "entity.switch.outlet",
        "entity.light.dimmer",
        "entity.switch.outlet_power",
    ):
        slot = _CHANNEL.fullmatch(label)
        if slot and (grouped or slot[1] and slot[1] == device.get("name_suffix")):
            return f"{slot[2]}번" if ko else f"Channel {slot[2]}"
        if label == name and not grouped:
            return None
    return label
