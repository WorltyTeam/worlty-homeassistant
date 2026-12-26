"""Atomic hub Device transfers and correlated observations."""

from __future__ import annotations

import copy
import json
import math
import re
from collections import ChainMap
from dataclasses import replace
from typing import Any

from .display_name import display_names
from .input import _number, input_capabilities, interphone_modes
from .model import (
    DeviceRecord,
    WorltyModel,
    WorltyModelChange,
    WorltyResource,
    projections,
)
from .naming import INTERPHONE_TIME_KEYS
from .wdp.generated_external_platform import CAPABILITY_BY_ID

_MAX_RECORDS = 10240
_MAX_BUFFER_BYTES = 16 * 1024 * 1024
_EMPTY = DeviceRecord()
_COLLECTIONS = {
    "se": ("st", "ent"),
    "sd": ("st", "dev"),
    "me": ("md", "ent"),
    "md": ("md", "dev"),
    "mv": ("md", "vw"),
}
_STATE_KEYS = {
    "1": "v",
    "2": "br",
    "3": "tt",
    "4": "ct",
    "5": "m",
    "6": "f",
    "12": "a",
    "14": "vm",
    "15": "speed",
    "16": "pos",
    "30": "swing",
    "31": "br_level",
    "54": "color_temperature",
    "58": "fan_percentage",
}
_STATE_TYPES = {"1": 1, **dict.fromkeys(("5", "6", "12", "14", "15", "30"), 3)}
_CONTROL_KEYS = {v: k for k, v in _STATE_KEYS.items() if k not in ("4", "12")}
_CONTROL_KEYS["cover_action"] = "57"
_ACTIONS = {
    k: {i["value"] for i in CAPABILITY_BY_ID[int(_CONTROL_KEYS[k])]["values"]}
    for k in ("swing", "cover_action")
}
_ENTRANCES = {"view.interphone.home": "home", "view.interphone.apartment": "apartment"}
_MODE_KEYS = {
    f"entity.setting.interphone.{name}.mode": name for name in _ENTRANCES.values()
}
_PHONE_KEYS = (*_MODE_KEYS, *INTERPHONE_TIME_KEYS)
_VIEW_KEYS = tuple(_ENTRANCES)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 128


def _bytes(value):
    return len(
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode(
            "utf-8", errors="surrogatepass"
        )
    )


def _cost(ident, record):
    """Bill the live data and retained revision evidence, including tombstones."""
    return (
        (_bytes(record.row) if record.row else 0)
        + (_bytes((ident, record.revision)) if record.revision >= 0 else 0)
        + (_bytes((ident, record.versions)) if record.versions else 0)
    )


def _origin(device):
    source = _mapping((device or {}).get("src"))
    return tuple(source.get(k) for k in ("ow", "pv", "iid", "nid"))


def _merge(old, sample, partial):
    """A subscription replaces omitted fields. A receipt only fills or advances them."""
    rv = sample["rv"]
    previous = old.row or {}
    row = previous | sample
    row["rv"] = previous.get("rv", 0) if partial else rv
    row["ts"] = max(
        (v if type(v) is int else 0) for v in (previous.get("ts"), sample.get("ts"))
    )
    versions = old.versions.copy()
    for section in ("st", "tx"):
        prior = _mapping(previous.get(section))
        incoming = sample.get(section, {})
        if not isinstance(incoming, dict):
            row[section] = {
                k: v for k, v in prior.items() if versions.get(k, 0) > rv
            } or incoming
            continue
        values = prior.copy()
        if not partial:
            for key in prior.keys() - incoming.keys():
                if versions.get(key, 0) <= rv:
                    values.pop(key)
                    versions[key] = rv
        for key, value in incoming.items():
            seen = versions.get(key, -1)
            if rv > seen or (not partial and rv == seen):
                values[key] = value
                versions[key] = rv
        row[section] = values
    return DeviceRecord(
        old.revision if partial else rv,
        row,
        versions,
        old.removed_at,
        partial and old.uncertain,
    )


def _advance(kind, old, item, full, partial):
    """Resolve one independent collection revision, including equal-cut conflicts."""
    delete = type(item) is int
    rv = item if delete else item["rv"]
    if rv < old.revision:
        return old
    if rv == old.revision and (not partial or old.row is None):
        if not old.row or kind == "mv":
            return old
        if delete:
            if not full or max(old.versions.values(), default=-1) > rv:
                return old
            conflict = True
        elif kind == "md" and _origin(old.row) != _origin(item):
            conflict = True
        elif full and old.uncertain:
            conflict = (
                any(old.row.get(k, {}) != item.get(k, {}) for k in ("st", "tx"))
                if kind == "se"
                else old.row != item
            )
        else:
            return old
        return replace(old, uncertain=conflict) if conflict != old.uncertain else old
    if not delete:
        return _merge(old, item, partial) if kind == "se" else DeviceRecord(rv, item)
    newer = {k: v for k, v in old.versions.items() if v > rv}
    retained = None
    if newer:
        retained = old.row.copy()
        for section in ("st", "tx"):
            retained[section] = {
                k: v for k, v in _mapping(retained.get(section)).items() if k in newer
            }
    return DeviceRecord(rv, retained, newer, rv)


def _metadata(row):
    data = {
        "id": row["id"],
        "rv": row["rv"],
        "enabled": row.get("en") is True,
        "visibility": "visible" if row.get("vis") == 1 else "hidden",
    }
    for k, name in (("nm", "name"), ("nk", "name_key"), ("ns", "name_suffix")):
        if isinstance(row.get(k), str):
            data[name] = row[k]
    if names := display_names(row.get("dn")):
        data["display_names"] = names
    return data


def _device(row):
    source = _mapping(row.get("src"))
    return {
        **_metadata(row),
        "members": row["mb"] if isinstance(row.get("mb"), list) else [],
        "source": {
            "owner": source.get("ow"),
            "provider_id": source.get("pv"),
            "provider": source.get("pv"),
            "instance_id": source.get("iid"),
            "native_key": source.get("nid"),
            "manufacturer": source.get("mf"),
            "model": source.get("mdl"),
        },
    }


def _descriptor(row, key, raw):
    """Reject invalid event and light declarations before optional fields are sanitized."""
    if row.get("tp") == 5 and key == "17":
        ev = raw.get("ev", [])
        if (
            type(row.get("cls", 0)) is not int
            or type(raw.get("ed", 0)) is not int
            or not isinstance(ev, list)
            or any(type(v) is not int for v in ev)
            or len(ev) != len(set(ev))
        ):
            return None
    if row.get("tp") == 3 and key in ("32", "33", "72"):
        # The input contract must inspect the unsanitized declaration.
        return copy.deepcopy(raw)
    result = {"vt": 0}
    for k, v in raw.items():
        if (
            k in ("vt", "ac", "ed", "pr", "ml", "sc")
            and type(v) is int
            or k in ("mn", "mx", "st")
            and _number(v)
            or k == "un"
            and isinstance(v, str)
        ):
            result[k] = v
        elif k in ("ev", "fv") and isinstance(v, list):
            result[k] = [item for item in v if type(item) is int]
    return result


def _define(resource, row, prior):
    """Names can change without replacing a stable descriptor or its write authority."""
    caps = _mapping(row.get("cp"))
    metadata = _metadata(row)
    metadata.update(
        device_id=row.get("did", ""),
        tp=row.get("tp"),
        cls=row.get("cls"),
        statistics=_mapping(row.get("stat")),
    )
    if prior and all(_equal(row.get(k), prior.get(k)) for k in ("tp", "cls", "cp")):
        metadata.update(cp=resource.metadata["cp"], co=resource.overrides)
        resource.metadata = metadata
        if all(_equal(row.get(k), prior.get(k)) for k in ("nk", "en", "vis")):
            return
        inputs = None
    else:
        fields, writes, readable = {}, {}, set()
        for key, value in caps.items():
            if not isinstance(value, dict):
                continue
            if type(value.get("ac")) is int and value["ac"] & 1:
                readable.add(key)
            if (field := _descriptor(row, key, value)) is not None:
                fields[key] = field
        metadata.update(
            cp=[
                int(k)
                for k in caps
                if isinstance(k, str) and re.fullmatch("[0-9]{1,9}", k)
            ],
            co=fields,
        )
        resource.metadata = metadata
        inputs = input_capabilities(resource)
        if resource.entity_type == 3:
            for key in ("32", "33", "72"):
                if int(key) not in inputs:
                    fields.pop(key, None)
        for key, field in fields.items():
            if field.get("ac", 0) & 2:
                old = resource.writes.get(key)
                writes[key] = old if old == field else copy.deepcopy(field)
        retired = resource.readable - readable
        levels = (
            resource.light_levels(fields.get("31", {})) if row.get("tp") == 3 else ()
        )
        if "31" in resource.readable and resource.levels != levels:
            retired = retired | {"31"}
        if retired:
            resource.revoked = resource.revoked | dict.fromkeys(retired, row["rv"])
        resource.levels = levels
        resource.writes = writes
        resource.readable = frozenset(readable.intersection(fields))
        resource.unreadable = frozenset(
            (caps.keys() | resource.revoked.keys()) - readable
        )
    resource.projections = tuple(projections(resource, inputs))


def _equal(a, b):
    """Compare declarations without treating True, 1 and 1.0 as identical."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_equal(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _state(resource, row):
    """Project supported readable values without exposing unknown wire extensions."""
    readable = resource.readable
    values = {k: v for k, v in _mapping(row.get("st")).items() if k in readable}
    text = {k: v for k, v in _mapping(row.get("tx")).items() if k in readable}
    kind = resource.entity_type
    result = {}
    if kind == 7:
        result["input"] = values | text
    elif kind in (3, 8):
        keys = ("13",) if kind == 8 else ("32", "33", "54", "72")
        if controls := {k: values[k] for k in keys if k in values}:
            result["input"] = controls
    for cap in values.keys() & _STATE_KEYS.keys():
        value = values[cap]
        expected = _STATE_TYPES.get(cap, 2)
        if resource.overrides[cap].get("vt", expected) != expected:
            continue
        if cap == "1":
            if kind != 5 and type(value) in (int, bool) and value in (0, 1):
                result["v"] = bool(value)
        elif _number(value):
            result[_STATE_KEYS[cap]] = value
    if kind == 5 and type(values.get("17")) is int:
        result["v"] = values["17"]
    if kind == 9 and "pos" in result:
        result["v"] = result["pos"]
    if kind in (1, 2, 7):
        readable = readable.intersection(map(str, resource.capabilities))
        if kind == 1:
            # Select the declared status even when it is missing or unreadable.
            primary = "11" if resource.entity_class == 7 else "21"
            if int(primary) in resource.capabilities:
                result.pop("v", None)
                if resource.overrides.get(primary, {}).get("vt") != 1:
                    return result
                readable = readable.intersection({primary})
            elif readable <= {"20", "24"}:
                # A fault code or timestamp alone cannot stand in for a status.
                return result
        if len(readable) != 1:
            return result
        (cap,) = readable
        value = text.get(cap, values.get(cap))
        vt = resource.overrides[cap].get("vt")
        if vt == 1 and type(value) in (int, bool) and value in (0, 1):
            result["v"] = bool(value)
        elif vt in range(2, 9) and _number(value) or vt == 9 and isinstance(value, str):
            result["v"] = value
    return result


def _observe(resource, record, sample):
    """Keep actual climate reports distinct from presentation-only invalidation."""
    previous = resource.state
    resource.observation = record
    if not record.row:
        resource.state = {}
        resource.last_heat_on_revision = 0
        return
    state = resource.state = _state(resource, record.row)
    if resource.entity_type != 8:
        return
    versions = record.versions
    power, mode, action = (versions.get(k, 0) for k in ("1", "5", "12"))
    boiler = resource.entity_class == 1
    if boiler:
        if state.get("v") is True:
            resource.last_heat_on_revision = power
        if state.get("m") == 6 and resource.last_heat_on_revision > mode:
            state.pop("m")
    if "a" not in state or action >= resource.state_revision:
        return
    if sample and sample["rv"] == action and "12" in _mapping(sample.get("st")):
        previous = _state(resource, sample)
    changed = any(
        versions.get(k, 0) > action and state.get(name) != previous.get(name)
        for k, name in (("3", "tt"), ("4", "ct"))
    )
    heating = boiler and all(
        s.get("v") is True and s.get("m") == 1 and s.get("a") == 1
        for s in (state, previous)
    )
    if (
        boiler
        and (changed or previous.get("a") != state["a"])
        or action < max(power, mode)
        and not heating
    ):
        state.pop("a")


def _entrances(views, records, entities):
    """Only unambiguous timers on the same device inherit an entrance label."""
    contexts = {}
    for ident in views:
        view = records["mv", ident].row
        label = _ENTRANCES[view["nk"]]
        members = view.get("mb")
        ref = _mapping(_mapping(view.get("dsp")).get("sec"))
        key, cap = ref.get("eid"), ref.get("cp")
        if type(cap) is not int or cap != 26 or not isinstance(members, list):
            continue
        ids = {m["eid"] for m in members if _identifier(_mapping(m).get("eid"))}
        if len(ids) != len(members) or not _identifier(key) or key not in ids:
            continue
        anchor = entities.get(key)
        if not anchor or not interphone_modes(anchor):
            continue
        parent = anchor.device_id
        if not parent or not records.get(("md", parent), _EMPTY).row:
            continue
        group = [r for i in ids if (r := entities.get(i))]
        if _MODE_KEYS.get(anchor.metadata.get("name_key")) != label or any(
            _MODE_KEYS.get(r.metadata.get("name_key"), label) != label for r in group
        ):
            continue
        for r in group:
            if (
                r.device_id == parent
                and r.entity_type == 7
                and r.entity_class == 0
                and r.metadata.get("name_key") in INTERPHONE_TIME_KEYS
            ):
                contexts.setdefault(r.entity_id, set()).add(label)
    return {k: next(iter(v)) for k, v in contexts.items() if len(v) == 1}


def _retained_state(record, resource, prior, fresh, clear):
    """Clear stale observations while retaining newer versions and unknown fields."""
    row = record.row
    if clear:
        row = dict(row, st=fresh.get("st", {}), tx=fresh.get("tx", {}))
    blocked = resource.unreadable
    if (
        prior
        and prior.revoked.get("31") != resource.revoked.get("31")
        and not (fresh and record.versions.get("31") == fresh["rv"])
    ):
        blocked = blocked | {"31"}
    if blocked:
        for section in ("st", "tx"):
            fields = _mapping(row.get(section))
            if not blocked.isdisjoint(fields):
                keep = {k: v for k, v in fields.items() if k not in blocked}
                row = {**row, section: keep}
    return record if row is record.row else replace(record, row=row)


class DeviceSyncReceiver:
    """Assemble pages and commit sparse changes to the record store and HA together."""

    def __init__(self, model: WorltyModel):
        """Start with no accepted epoch. Only a complete baseline may replace HA state."""
        self.model = model
        self.epoch = None
        self._views = set()
        self._entrances = {}
        self._retained_bytes = 0
        self.abort()

    def abort(self):
        """Keep committed data when a transfer or its owning session ends."""
        self._transfer = None
        self._deferred_pages = []
        self._deferred_bytes = 0

    def defer_subscription(self, page):
        """Retain an owned subscription page within the recovery budget."""
        size = self._page_size(page)
        if (
            len(self._deferred_pages) >= _MAX_RECORDS
            or self._deferred_bytes + size > _MAX_BUFFER_BYTES
        ):
            raise ValueError("Device transfer exceeds local byte capacity")
        self._deferred_pages.append((copy.deepcopy(page), size))
        self._deferred_bytes += size

    def pages(self, page, query):
        """Drain subscription traffic only behind a complete query."""
        yield page, None
        if query and page["fin"]:
            pending, self._deferred_pages = self._deferred_pages, []
            self._deferred_bytes = 0
            yield from pending

    def accept(self, page, *, queued_size=None):
        """Validate and index each wire row exactly once before publishing."""
        try:
            size = self._page_size(page) if queued_size is None else queued_size
            identity = tuple(page[k] for k in ("ep", "sid", "sm", "tc", "sc", "rev"))
            if self._transfer is None:
                if page["sm"] != 1 and page["ep"] != self.epoch:
                    raise ValueError("Device epoch requires a full baseline")
                self._transfer = (
                    copy.deepcopy(identity),
                    {},
                    dict.fromkeys(_COLLECTIONS, 0),
                    set(),
                )
                self._received_bytes = 0
            expected, changes, counts, cursors = self._transfer
            if identity != expected:
                raise ValueError("Device transfer identity changed before completion")
            self._received_bytes += size
            if self._received_bytes > _MAX_BUFFER_BYTES:
                raise ValueError("Device transfer exceeds local byte capacity")
            for kind, (section, field) in _COLLECTIONS.items():
                items = page[section][field]
                removed = page.get("rm", {}).get(kind, [])
                if not isinstance(items, list) or not isinstance(removed, list):
                    raise ValueError("Device collection must be an array")
                if len(items) + len(removed) != page["pc"][kind]:
                    raise ValueError("Device page collection count mismatch")
                counts[kind] += page["pc"][kind]
                if counts[kind] > page["sc"][kind]:
                    raise ValueError("Device transfer exceeds declared membership")
                for delete, batch in ((False, items), (True, removed)):
                    for row in batch:
                        if (
                            not isinstance(row, dict)
                            or not _identifier(row.get("id"))
                            or type(row.get("rv")) is not int
                            or row["rv"] < 0
                        ):
                            raise ValueError(
                                "Device record identity/revision is invalid"
                            )
                        key = kind, row["id"]
                        if key in changes:
                            raise ValueError("Device transfer repeated a collection ID")
                        if delete:
                            changes[key] = row["rv"]
                        elif queued_size is not None or (
                            page["fin"]
                            and self.epoch == page["ep"]
                            and row["rv"]
                            <= self.model.records.get(key, _EMPTY).revision
                        ):
                            # Same or older subscription rows can only compare with retained data.
                            changes[key] = row
                        else:
                            changes[key] = copy.deepcopy(row)
            if not page["fin"]:
                cursor = page.get("nc")
                if type(cursor) not in (str, int) or not cursor or cursor in cursors:
                    raise ValueError("Device cursor is missing or repeated")
                cursors.add(cursor)
                return None
            if any(n != page["sc"][k] for k, n in counts.items()):
                raise ValueError("Incomplete Device membership")
            self._transfer = None
            return self._commit(changes, page)
        except (KeyError, TypeError, ValueError, OverflowError) as err:
            self.abort()
            raise ValueError("Invalid or incomplete Device transfer") from err

    @staticmethod
    def _page_size(page):
        if not isinstance(page, dict) or type(page.get("fin")) is not bool:
            raise ValueError("Device transfer completion is invalid")
        if type(page.get("sm")) is not int or page["sm"] not in (1, 2):
            raise ValueError("Device transfer operation is not understood")
        if not _identifier(page.get("ep")) or not _identifier(page.get("sid")):
            raise ValueError("Device transfer identity is invalid")
        if page["sm"] == 2 and page.get("bep") != page["ep"]:
            raise ValueError("Delta base epoch mismatch")
        if not isinstance(page.get("rm", {}), dict):
            raise ValueError("Device removal collection is invalid")
        for key, total in (("sc", "tc"), ("pc", "cnt"), ("rev", None)):
            values = _mapping(page.get(key))
            if any(
                type(values.get(k)) is not int or values[k] < 0 for k in _COLLECTIONS
            ):
                raise ValueError("Device transfer collection counters are invalid")
            if total is None:
                continue
            if type(page.get(total)) is not int or not 0 <= page[total] <= _MAX_RECORDS:
                raise ValueError("Device transfer exceeds local record capacity")
            if page[total] != sum(values[k] for k in _COLLECTIONS):
                raise ValueError("Device transfer count mismatch")
        return _bytes(page)

    def observe(self, epoch, row):
        """Apply a correlated receipt without repeating transport validation."""
        if epoch != self.epoch:
            raise ValueError("Control result epoch changed")
        if row["id"] not in self.model.entities:
            return WorltyModelChange()
        return self._commit({("se", row["id"]): copy.deepcopy(row)})

    def _commit(self, changes, page=None):
        """Resolve a complete transfer or a partial receipt, then publish atomically."""
        model = self.model
        reset = page is not None and page["ep"] != self.epoch
        full = page is not None and page["sm"] == 1
        base = WorltyModel() if reset else model
        if full:
            for key, record in base.records.items():
                if record.row and key not in changes:
                    changes[key] = page["rev"][key[0]]

        pending, devices, entities = {}, {}, {}
        affected, parents, events = set(), set(), set()
        views = set() if reset else self._views
        layout = reset
        for key, item in changes.items():
            kind, ident = key
            old = base.records.get(key, _EMPTY)
            new = _advance(kind, old, item, full, page is None)
            if new is old:
                continue
            pending[key] = new
            if kind == "mv":
                relevant = (new.row or {}).get("nk") in _VIEW_KEYS
                if not relevant and ident not in views:
                    continue
                if views is self._views:
                    views = views.copy()
                layout = True
                if relevant:
                    views.add(ident)
                else:
                    views.remove(ident)
            elif kind in ("md", "sd"):
                parents.add(ident)
                children = base.children.get(ident, ())
                affected.update(children)
                if kind == "md":
                    devices[ident] = _device(new.row) if new.row else None
                    if views and not layout and bool(old.row) != bool(new.row):
                        layout = any(
                            base.entities[i].metadata.get("name_key") in _MODE_KEYS
                            for i in children
                        )
            else:
                affected.add(ident)
                if views and not layout and kind == "me":
                    layout = any(
                        (r or {}).get("nk") in _PHONE_KEYS for r in (old.row, new.row)
                    )
        if not pending and not reset:
            return WorltyModelChange()

        records = pending if reset else ChainMap(pending, base.records)
        for ident in affected:
            key = "se", ident
            old = base.records.get(key, _EMPTY)
            state = pending.get(key, old)
            prior = base.entities.get(ident)
            meta = pending.get(("me", ident))
            if meta and not meta.row:
                if state.row:
                    cutoff = max([state.revision, *state.versions.values()])
                    pending[key] = DeviceRecord(cutoff, removed_at=cutoff)
                entities[ident] = None
                continue
            if not prior and not meta:
                continue

            r = entities[ident] = copy.copy(prior) if prior else WorltyResource(ident)
            if meta:
                _define(r, meta.row, base.records.get(("me", ident), _EMPTY).row)
            parent = r.device_id if meta else prior.origin[0]
            device_key = "md", parent
            device = pending.get(device_key) or base.records.get(device_key, _EMPTY)
            if meta or parent in devices:
                # A delayed parent must still match the last known source.
                missing = prior and parent and not device.row
                native = prior.origin[-4:] if missing else _origin(device.row)
                r.origin = r.identity(parent, native)
            check = prior and (meta or parent in parents or state.uncertain)
            if check and (
                prior.origin != r.origin or not base.resource_available(r, records)
            ):
                r.control_identity = object()

            clear = device.uncertain or (prior and prior.origin[-4:] != r.origin[-4:])
            unchanged = (
                prior and prior.overrides is r.overrides and state is r.observation
            )
            if unchanged and not (clear and state.row):
                continue
            sample = _mapping(changes.get(key)) if state is not old else {}
            if state.row:
                # Only a complete state row can advance the record revision.
                fresh = sample if state.revision > old.revision else {}
                if device.uncertain:
                    fresh = {}
                if (
                    not full
                    and not clear
                    and r.entity_type == 5
                    and "17" in r.readable
                    and "17" in _mapping(fresh.get("st"))
                    and fresh["rv"] > old.versions.get("17", -1)
                ):
                    events.add(ident)
                retained = _retained_state(state, r, prior, fresh, clear)
                if retained is not state:
                    pending[key] = state = retained
            _observe(r, state, sample)

        entrances = {} if reset else self._entrances
        if layout and (views or entrances):
            projected = ChainMap(entities, base.entities)
            updated = _entrances(views, records, projected)
            for ident in updated.keys() | entrances.keys():
                r = projected.get(ident)
                if not r or r.metadata.get("interphone_entrance") == updated.get(ident):
                    continue
                metadata = r.metadata.copy()
                if ident in updated:
                    metadata["interphone_entrance"] = updated[ident]
                else:
                    metadata.pop("interphone_entrance", None)
                entities[ident] = replace(r, metadata=metadata)
            entrances = updated

        size = 0 if reset else self._retained_bytes
        count = len(base.records)
        for key, new in pending.items():
            old = base.records.get(key)
            count += old is None
            size += _cost(key[1], new) - (_cost(key[1], old) if old else 0)
        if size > _MAX_BUFFER_BYTES or count > _MAX_RECORDS:
            raise ValueError("Device records exceed local memory capacity")

        # Keep the model object used by HA. A new epoch replaces all of its records.
        catalog, removed = model.apply_catalog(entities, devices, reset)
        base.records.update(pending)
        model.records = base.records
        self._retained_bytes = size
        self._views, self._entrances = views, entrances
        if reset:
            self.epoch = page["ep"]
        return WorltyModelChange(
            catalog=frozenset(catalog),
            all_ids=frozenset(entities.keys() | catalog),
            updated_devices=frozenset(parents & model.devices.keys()),
            removed_devices=frozenset(removed),
            events=frozenset(events),
        )

    @staticmethod
    def valid_control_row(row):
        """Validate the shared receipt shape before any observation is applied."""
        return (
            isinstance(row, dict)
            and type(row.get("rv")) is int
            and row["rv"] > 0
            and isinstance(row.get("st", {}), dict)
            and isinstance(row.get("tx", {}), dict)
        )

    def control_observation(self, target, item, before, row):
        """Validate the reported types and retain current samples, including companions."""
        rv = row["rv"]
        current = self.model.entities[target.entity_id]
        old, latest = before.observation, current.observation
        deleted = rv <= latest.removed_at
        stale = False
        clean = dict(row)
        fallback = before.state_revision
        state = row.get("st", {})
        if (
            target.entity_type == 8
            and target.entity_class == 1
            and state.get("1") == 1
            and state.get("5") == 6
        ):
            return None
        for section, request in (("st", "cp"), ("tx", "tx")):
            wanted = item.get(request, {})
            values = row.get(section, {})
            accepted = clean[section] = {}
            for key in values.keys() | wanted.keys():
                field = target.overrides.get(key, {})
                vt = field.get("vt")
                readable = key in target.readable and (vt == 9) == (section == "tx")
                floor = old.versions.get(key, fallback) if readable else fallback
                reject = (
                    deleted
                    or rv < floor
                    or current.revoked.get(key) != before.revoked.get(key)
                )
                if key in values:
                    value = values[key]
                    if section == "tx":
                        valid = isinstance(value, str) and field.get("vt", 9) == 9
                    elif vt == 1:
                        valid = type(value) is int and value in (0, 1)
                    elif vt == 9:
                        return None
                    elif vt in range(3, 9) or key in ("31", "32", "54"):
                        valid = type(value) is int and _number(value)
                    else:
                        valid = _number(value)
                    if not valid or (
                        section == "st"
                        and key == "32"
                        and not 0 <= value <= field.get("mx", 100)
                    ):
                        return None
                    if readable:
                        for record in (old, latest):
                            actual = (record.row or {}).get(section)
                            if (
                                rv == record.versions.get(key)
                                and isinstance(actual, dict)
                                and actual.get(key) != value
                            ):
                                reject = True
                        if not reject:
                            accepted[key] = value
                if reject and key in wanted:
                    stale = True
        return (clean if clean["st"] or clean["tx"] else None), stale

    def control_cp(self, resource, state: dict[str, Any]) -> dict[str, int | float]:
        """Validate state keys and values and map them to WDP capability IDs."""
        if not state or not state.keys() <= _CONTROL_KEYS.keys():
            raise ValueError("Unsupported or empty control")
        if resource.is_gas_valve and state != {"v": False}:
            raise ValueError("Gas valves support closing only")
        result = {}
        for key, value in state.items():
            cap = _CONTROL_KEYS[key]
            if key == "v":
                if not isinstance(value, bool):
                    raise ValueError("Power must be boolean")
                if not resource.supports_power(value):
                    raise ValueError("Requested power direction is not writable")
                value = int(value)
            elif not _number(value):
                raise ValueError("Control value must be finite numeric")
            if key in {"br_level", "color_temperature"} and type(value) is not int:
                raise ValueError("Light level and color temperature must be integers")
            if key == "color_temperature" and (resource.entity_type != 3 or value <= 0):
                raise ValueError("Color temperature must be positive Kelvin on a light")
            descriptor = resource.overrides.get(cap, {})
            choices = descriptor.get("ev")
            if key != "v":
                if not resource.writable(int(cap)):
                    raise ValueError(f"Capability {cap} is not writable")
                if choices is not None and value not in choices:
                    raise ValueError(f"Unsupported value for capability {cap}")
            if key in _ACTIONS and (
                type(value) is not int
                or descriptor.get("vt") != 3
                or choices is None
                or value not in _ACTIONS[key]
            ):
                raise ValueError(f"Unsupported action for capability {cap}")
            minimum, maximum = descriptor.get("mn"), descriptor.get("mx")
            if (minimum is not None and value < minimum) or (
                maximum is not None and value > maximum
            ):
                raise ValueError(f"Value out of range for capability {cap}")
            step = descriptor.get("st")
            if descriptor.get("vt") == 2 and minimum is not None and step and step > 0:
                increments = (value - minimum) / step
                if not math.isclose(
                    increments, round(increments), rel_tol=0, abs_tol=1e-6
                ):
                    raise ValueError(
                        f"Value does not match the step for capability {cap}"
                    )
            result[cap] = value
        if resource.entity_type == 6 and result.get("1") == 1 and result.get("14") == 2:
            # An explicit AUTO request leaves the speed to the hub. Validate
            # all supplied fields first, then exclude manual speed from the goal.
            if result.get("15") in (1, 2, 3, 5, 7):
                result.pop("15")
            if result.get("58", 0) > 0:
                result.pop("58")
        return result
