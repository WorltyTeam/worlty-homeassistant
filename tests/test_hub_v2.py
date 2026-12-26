"""Worlty Hub V2 wire, state, and Home Assistant regression cases.

Run in an installed Home Assistant environment:
python -m unittest discover -s tests -p 'test_hub_v2.py'
"""

import asyncio
import copy
import json
import re
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate import ClimateEntityFeature, HVACMode
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.light import ColorMode
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.worlty_core.climate import WorltyClimate
from custom_components.worlty_core.cover import WorltyCover
from custom_components.worlty_core.errors import WorltyRequestError
from custom_components.worlty_core.event import WorltyEvent
from custom_components.worlty_core.fan import WorltyFan
from custom_components.worlty_core.light import WorltyLight
from custom_components.worlty_core.protocol import (
    WorltyLocalClient,
    valid_binding_generation,
)
from custom_components.worlty_core.runtime import WorltyRuntime

ENTITY = "05854006-68d0-44fd-b326-87656cae82f8"
OTHER = "d8d6946a-5185-4cee-ac82-6d5e20d8214f"
DEVICE = "9e35fb92-a2bc-45e8-8f2b-b631ecda0aa7"
SECOND = "cea1a5c1-d918-4db3-bdad-401806c8a31f"
GROUP = "b2908f60-0079-48d6-b2f8-638d0d714257"
INSTANCE = "a3981585-56aa-475f-a008-cfb35f557b2e"
EPOCH = "0000000000000001"
KEYS = {
    "me": ("md", "ent"),
    "md": ("md", "dev"),
    "mv": ("md", "vw"),
    "se": ("st", "ent"),
    "sd": ("st", "dev"),
}
POWER = {"vt": 1, "ac": 3}
PERCENT = {"vt": 2, "ac": 3, "mn": 0, "mx": 100, "st": 1}


def entity(caps, *, rv=10, kind=3, klass=0, ident=ENTITY, parent=DEVICE, enabled=True):
    """Build an enabled wire entity with explicit capability descriptors."""
    return {
        "id": ident,
        "did": parent,
        "rv": rv,
        "tp": kind,
        "cls": klass,
        "en": enabled,
        "vis": 1,
        "cp": caps,
    }


def device(ident=DEVICE, *, rv=10, native="YQ", members=()):
    """Build one known device and native origin."""
    return {
        "id": ident,
        "rv": rv,
        "en": True,
        "vis": 1,
        "src": {"ow": 0, "pv": 1, "iid": INSTANCE, "nid": native},
        "mb": [{"eid": member, "ord": n} for n, member in enumerate(members)],
    }


def state(values, rv=10, ident=ENTITY):
    """Build one state observation with a target-local version."""
    return {"id": ident, "rv": rv, "ts": rv, "st": values}


def page(*, metadata=(), devices=(), observations=(), statuses=(), delta=False):
    """Build a complete Device API page independent of firmware captures."""
    graph = {
        "md": {"ent": list(metadata), "dev": list(devices), "vw": []},
        "st": {"ent": list(observations), "dev": list(statuses)},
    }
    counts = {
        key: len(graph[section][collection])
        for key, (section, collection) in KEYS.items()
    }
    revision = {
        key: max((row["rv"] for row in graph[section][collection]), default=0)
        for key, (section, collection) in KEYS.items()
    }
    return {
        **graph,
        "sv": 6,
        "ep": EPOCH,
        "sid": "1" * 32,
        "sm": 2 if delta else 1,
        "bep": EPOCH,
        "pc": counts,
        "sc": counts,
        "cnt": sum(counts.values()),
        "tc": sum(counts.values()),
        "rev": revision,
        "fin": True,
    }


def status_page(av, rv):
    """Send an actual device availability observation."""
    return page(delta=True, statuses=[{"id": DEVICE, "rv": rv, "av": av}])


class HubTests(IsolatedAsyncioTestCase):
    """Exercise production helpers and HA entity methods with a synthetic peer."""

    async def asyncSetUp(self):
        """Use a connected synthetic Local API client with no sockets."""
        self.hass = SimpleNamespace(
            config=SimpleNamespace(language="en"), loop=asyncio.get_running_loop()
        )
        self.entry = SimpleNamespace(
            entry_id="hub-test", data={"device_id": "hub-test"}
        )
        with patch("custom_components.worlty_core.runtime.Store"):
            self.hub = WorltyRuntime(self.hass, self.entry)
        self.hub.connected = True
        client, _ = self.use_local_client()
        self.hub._device_subscription_rid = "subscribe"
        self.hub._device_sync_ready = True
        self.sent = []
        self.reply = None
        self.before_reply = None
        self.progress = []

        def publish(change, *, full=False):
            self.hub._remember_control_sources(change, full=full)
            self.hub._notify(change)

        async def send(frame):
            (item,) = frame["payload"]["it"]
            self.sent.append(item)
            if self.before_reply is not None:
                await self.before_reply()
            for revision, values in self.progress:
                await self.deliver_control(client, frame, revision, values, "accepted")
                self.assertFalse(client._pending[frame["rid"]].done())
            await self.deliver_control(client, frame, *self.reply)
            if not client._pending[frame["rid"]].done():
                # No more simulated frames are available for this request.
                raise WorltyRequestError("sent_unconfirmed")

        self.hub._publish_device_change = publish
        client._websocket.send_json = send

    async def deliver(self, frame, rid="subscribe"):
        """Send a page through the real runtime and receiver."""
        return await self.hub._async_handle_message(
            {
                "t": "platform_update",
                "contract": "PadDeviceSyncPage",
                "rid": rid,
                "payload": frame,
            }
        )

    async def seed(self, caps, values, *, kind=3, klass=0):
        """Apply a powered or idle entity baseline."""
        await self.deliver(
            page(
                metadata=[entity(caps, kind=kind, klass=klass)],
                devices=[device()],
                observations=[state(values)],
            )
        )

    def values(self, ident=ENTITY):
        """Read the entity's projected state."""
        return self.hub.model.entities[ident].state

    async def test_r01_common_power_confirmation_matrix(self):
        """Use the shared 13 fixed inputs and expected results."""
        cases = (
            ("older", 0, 9, None, "confirmed", False, 0),
            ("equal", 0, 10, None, "confirmed", False, 0),
            ("noop-older", 0, 9, None, "confirmed_noop", False, 0),
            ("noop-equal", 0, 10, None, "confirmed_noop", False, 0),
            ("stable-noop", 1, 10, None, "confirmed_noop", True, 1),
            ("newer", 0, 11, None, "confirmed", True, 1),
            ("later-off", 0, 11, 0, "confirmed", True, 0),
            ("later-on", 0, 11, 1, "confirmed", True, 1),
            ("equal-later-off", 0, 10, 0, "confirmed", False, 0),
            ("equal-later-on", 0, 10, 1, "confirmed", False, 1),
            ("conflicting-terminal-version", 0, 12, 0, "confirmed", False, 0),
            ("older-unmodified", 1, 9, None, "confirmed_noop", False, 1),
            ("same-noop-then-change", 1, 10, 0, "confirmed_noop", True, 0),
        )
        for name, initial, revision, later, reason, success, final in cases:
            with self.subTest(name=name):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed({"1": POWER}, {"1": initial})

                async def observe(later=later):
                    await self.deliver(
                        page(observations=[state({"1": later}, 12)], delta=True)
                    )

                self.before_reply = observe if later is not None else None
                self.reply = (revision, {"1": 1}, reason)
                count = len(self.sent)
                if success:
                    await self.hub.async_set_state(ENTITY, {"v": True})
                else:
                    with self.assertRaises(HomeAssistantError) as caught:
                        await self.hub.async_set_state(ENTITY, {"v": True})
                    self.assertEqual(
                        caught.exception.translation_key, "hub_control_unconfirmed"
                    )
                self.assertEqual(len(self.sent), count + 1)
                self.assertEqual(self.sent[-1]["cp"], {"1": 1})
                self.assertIs(self.values()["v"], bool(final))

    async def test_r02_old_partial_response_after_control_and_same_version_removal(
        self,
    ):
        """Reject an old first observation before projection and honor state removal."""
        caps = {"1": POWER, "54": {"vt": 2, "ac": 3, "mn": 2000, "mx": 6500, "st": 1}}
        await self.seed(caps, {"1": 0})
        self.reply = (20, {"1": 1}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": True})
        self.reply = (11, {"54": 4200}, "confirmed")
        with self.assertRaises(HomeAssistantError) as caught:
            await self.hub.async_set_state(ENTITY, {"color_temperature": 4200})
        self.assertEqual(caught.exception.translation_key, "hub_control_unconfirmed")
        self.assertEqual(self.values(), {"v": True})
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed(caps, {"1": 1})

        async def remove():
            removed = page(delta=True)
            removed["rm"] = {"se": [{"id": ENTITY, "rv": 11}]}
            removed["pc"]["se"] = removed["sc"]["se"] = 1
            removed["rev"]["se"] = 11
            removed["cnt"] = removed["tc"] = 1
            await self.deliver(removed)

        self.before_reply = remove
        with self.assertRaises(HomeAssistantError) as caught:
            await self.hub.async_set_state(ENTITY, {"color_temperature": 4200})
        self.assertEqual(caught.exception.translation_key, "hub_control_unconfirmed")
        self.assertEqual(self.values(), {})

    async def test_r01_r02_new_fields_and_conflicting_controls(self):
        """Apply the target's issuance floor and retain legitimate equal-version fills."""
        caps = {"1": POWER, "54": {"vt": 2, "ac": 3, "mn": 2000, "mx": 6500, "st": 1}}
        for prior in ({}, {"54": 3000}):
            for revision, succeeds in ((9, False), (10, not prior), (11, True)):
                with self.subTest(prior=prior, revision=revision):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(caps, {"1": 1, **prior})
                    self.reply = (revision, {"54": 4200}, "confirmed")
                    if succeeds:
                        await self.hub.async_set_state(
                            ENTITY, {"color_temperature": 4200}
                        )
                        self.assertEqual(self.values()["color_temperature"], 4200)
                    else:
                        with self.assertRaises(HomeAssistantError) as caught:
                            await self.hub.async_set_state(
                                ENTITY, {"color_temperature": 4200}
                            )
                        self.assertEqual(
                            caught.exception.translation_key, "hub_control_unconfirmed"
                        )
                        self.assertEqual(
                            self.values().get("color_temperature"), prior.get("54")
                        )

    async def test_r02_equal_version_progress_can_fill_another_field(self):
        """Preserve a known value and allow a fresh sibling at the same version."""
        caps = {
            "1": POWER,
            "2": PERCENT,
            "31": {"vt": 2, "ac": 1, "mn": 0, "mx": 7, "st": 1},
        }
        await self.seed(caps, {"1": 0, "2": 0})
        self.progress = [(12, {"1": 1, "2": 75}), (12, {"2": 99, "31": 3})]
        self.reply = (11, {"1": 1, "2": 30}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": True, "br": 30})
        self.assertEqual(self.values(), {"v": True, "br": 75, "br_level": 3})

    async def test_r03_other_entity_revision_never_sets_the_floor(self):
        """Confirm A while B changes before or after the acknowledgement."""
        for earlier in (True, False):
            with self.subTest(earlier=earlier):
                self.hub._device_sync.__init__(self.hub.model)
                await self.deliver(
                    page(
                        metadata=[
                            entity({"1": POWER}),
                            entity({"1": POWER}, ident=OTHER),
                        ],
                        devices=[device()],
                        observations=[state({"1": 0}), state({"1": 0}, ident=OTHER)],
                    )
                )

                async def update_other():
                    await self.deliver(
                        page(observations=[state({"1": 1}, 20, OTHER)], delta=True)
                    )

                self.reply = (11, {"1": 1}, "confirmed")
                self.before_reply = update_other if earlier else None
                await self.hub.async_set_state(ENTITY, {"v": True})
                if not earlier:
                    await update_other()
                self.assertTrue(self.values()["v"])
                self.assertTrue(self.values(OTHER)["v"])

    async def test_r04_query_completion_accepts_immediate_subscription_delta(self):
        """The reader can process a new frame before the query waiter resumes."""
        for yields in range(3):
            with self.subTest(yields=yields):
                self.hub._device_sync.__init__(self.hub.model)
                caps = {"1": POWER, "2": PERCENT}
                await self.seed(caps, {"1": 0, "2": 0})
                self.hub._device_query_rid = "query"
                self.hub._device_sync_ready = False
                self.hub.connected = False
                await self.deliver(
                    page(
                        metadata=[entity(caps)],
                        devices=[device()],
                        observations=[state({"1": 0, "2": 0}, 11)],
                    ),
                    rid="query",
                )
                for _ in range(yields):
                    await asyncio.sleep(0)
                await self.deliver(
                    page(observations=[state({"1": 1, "2": 55}, 12)], delta=True)
                )
                self.assertEqual(self.values(), {"v": True, "br": 55})

    async def test_r05_replaced_source_drops_prior_values(self):
        """New or partial observations never reuse power from the old physical source."""
        for report in (None, {"2": 40}, {"1": 0, "2": 40}):
            with self.subTest(report=report):
                self.hub._device_sync.__init__(self.hub.model)
                self.hub._control_sources.clear()
                await self.seed({"1": POWER, "2": PERCENT}, {"1": 1, "2": 80})
                await self.deliver(
                    page(
                        devices=[device(rv=11, native="Yg")],
                        observations=[] if report is None else [state(report, 11)],
                        delta=True,
                    )
                )
                source = self.hub.control_source_replacements()[ENTITY]
                self.assertTrue(self.hub.async_confirm_control_source(ENTITY, source))
                self.assertEqual(
                    self.values().get("br"), None if report is None else 40
                )
                self.assertEqual(
                    self.values().get("v"),
                    None if not report or "1" not in report else False,
                )
        self.assertEqual(self.sent, [])

    async def test_r05_read_revocation_and_inflight_companion_value(self):
        """Drop obsolete values on capability changes, including delayed companion readback."""
        caps = {"1": POWER, "2": PERCENT}
        for request in ({"v": True}, {"v": True, "br": 80}):
            with self.subTest(request=request):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(caps, {"1": 1, "2": 80})

                async def revoke_restore():
                    await self.deliver(
                        page(
                            metadata=[
                                entity({**caps, "2": {**PERCENT, "ac": 2}}, rv=11)
                            ],
                            delta=True,
                        )
                    )
                    await self.deliver(page(metadata=[entity(caps, rv=12)], delta=True))
                    self.assertNotIn("br", self.values())

                self.before_reply = revoke_restore
                self.reply = (13, {"1": 1, "2": 80}, "confirmed_noop")
                if "br" in request:
                    with self.assertRaises(HomeAssistantError):
                        await self.hub.async_set_state(ENTITY, request)
                else:
                    await self.hub.async_set_state(ENTITY, request)
                self.assertEqual(self.values(), {"v": True})
                await self.deliver(
                    page(observations=[state({"1": 1, "2": 35}, 14)], delta=True)
                )
                self.assertEqual(self.values(), {"v": True, "br": 35})

    async def test_r05_equal_version_source_conflict_blocks_writes(self):
        """Do not use an unversioned replacement source for state or control."""
        caps = {"1": POWER}
        await self.seed(caps, {"1": 1})
        await self.deliver(
            page(
                metadata=[entity(caps)],
                devices=[device(native="Yg")],
                observations=[state({"1": 1})],
            )
        )
        self.assertFalse(
            self.hub.model.resource_available(self.hub.model.entities[ENTITY])
        )
        with self.assertRaises(HomeAssistantError):
            await self.hub.async_set_state(ENTITY, {"v": False})
        self.assertEqual(self.sent, [])
        await self.deliver(
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 0}, 11)],
            )
        )
        self.assertTrue(
            self.hub.model.resource_available(self.hub.model.entities[ENTITY])
        )

    async def test_r05_sequential_and_grouped_moves_preserve_known_entities(self):
        """Match complete grouping whether A, B, or both arrive first."""
        for order in ((ENTITY, OTHER), (OTHER, ENTITY), (None,)):
            with self.subTest(order=order):
                self.hub._device_sync.__init__(self.hub.model)
                self.hub._control_sources.clear()
                caps = {"1": POWER}
                await self.deliver(
                    page(
                        metadata=[
                            entity(caps),
                            entity(caps, ident=OTHER, parent=SECOND),
                        ],
                        devices=[device(), device(SECOND, native="Yg")],
                    )
                )
                group = device(GROUP, rv=11, native="Yw", members=(ENTITY, OTHER))
                moved = [
                    entity(caps, ident=ident, parent=GROUP, rv=11)
                    for ident in (ENTITY, OTHER)
                ]
                for member in order:
                    await self.deliver(
                        page(
                            metadata=moved
                            if member is None
                            else [e for e in moved if e["id"] == member],
                            devices=[group],
                            delta=True,
                        )
                    )
                await self.deliver(page(metadata=moved, devices=[group]))
                self.assertEqual(self.hub.control_source_replacements(), {})
                self.assertEqual(
                    {self.hub._control_sources[e][0] for e in (ENTITY, OTHER)}, {GROUP}
                )
        self.assertEqual(self.sent, [])

    async def test_r05_replacement_list_excludes_read_only_sensor(self):
        """Offer a real actuator or event without asking to approve a sibling sensor."""
        caps = {"1": POWER}
        read_only = {"10": {"vt": 2, "ac": 1}}
        await self.deliver(
            page(
                metadata=[entity(caps), entity(read_only, ident=OTHER, kind=2)],
                devices=[device()],
                observations=[state({"1": 1}), state({"10": 22}, ident=OTHER)],
            )
        )
        await self.deliver(page(devices=[device(rv=11, native="Yg")], delta=True))
        replacements = self.hub.control_source_replacements()
        self.assertEqual(set(replacements), {ENTITY})
        self.assertFalse(
            self.hub.async_confirm_control_source(OTHER, replacements[ENTITY])
        )
        self.assertTrue(
            self.hub.async_confirm_control_source(ENTITY, replacements[ENTITY])
        )
        self.assertEqual(self.sent, [])

    async def test_r05_raw_extensions_are_retained_without_projection(self):
        """Keep unknown wire observations out of HA state and command choices."""
        await self.seed({"1": POWER}, {"1": 1, "7": 123, "2": 91})
        receiver = self.hub._device_sync
        row = {**state({}, 11), "tx": {"27": "extension"}, "rid": "result"}
        receiver.observe(EPOCH, row)
        self.assertEqual(receiver.model.records["se", ENTITY].row["st"]["7"], 123)
        self.assertEqual(
            receiver.model.records["se", ENTITY].row["tx"]["27"], "extension"
        )
        self.assertEqual(self.values(), {"v": True})
        with self.assertRaises(ServiceValidationError):
            await self.hub.async_set_state(ENTITY, {"br": 91})
        self.assertEqual(self.sent, [])

    async def test_r05_temporarily_removed_parent_recovers_only_its_own_observation(
        self,
    ):
        """Retain the raw state while unavailable and clear it on a different source."""
        for native in ("YQ", "Yg"):
            with self.subTest(native=native):
                self.hub._device_sync.__init__(self.hub.model)
                self.hub._control_sources.clear()
                await self.seed({"1": POWER}, {"1": 1})
                removed = page(delta=True)
                removed["rm"] = {"md": [{"id": DEVICE, "rv": 11}]}
                removed["pc"]["md"] = removed["sc"]["md"] = 1
                removed["rev"]["md"] = 11
                removed["cnt"] = removed["tc"] = 1
                await self.deliver(removed)
                self.assertEqual(self.values(), {"v": True})
                self.assertFalse(
                    self.hub.model.resource_available(self.hub.model.entities[ENTITY])
                )
                with self.assertRaises(HomeAssistantError):
                    await self.hub.async_set_state(ENTITY, {"v": False})
                await self.deliver(
                    page(devices=[device(rv=12, native=native)], delta=True)
                )
                self.assertEqual(self.values(), {"v": True} if native == "YQ" else {})
                self.assertEqual(
                    set(self.hub.control_source_replacements()),
                    {ENTITY} if native == "Yg" else set(),
                )
        self.assertEqual(self.sent, [])

    async def test_r09_hub_manual_setup_needs_only_an_ip(self):
        """Accept omitted and cleared optional fields while checking the TLS identity."""
        from custom_components.worlty_core.config_flow import WorltyCoreConfigFlow

        target = "AABBCCDDEEFF"
        for optional, port in (
            ({}, 4433),
            ({"port": "", "binding_generation": ""}, 4433),
            ({"port": "5443"}, 5443),
        ):
            with self.subTest(optional=optional):
                flow = WorltyCoreConfigFlow()
                flow.context = {"source": "user"}
                flow.flow_id = "test-hub-ip"
                flow.handler = "worlty_core"
                flow._hub_is_registered = Mock(return_value=False)
                candidate = {
                    "device_id": "fixture",
                    "tls_target_id": target,
                    "tls_spki_sha256": "a" * 64,
                }
                form = await flow.async_step_approval()
                submitted = {"host": "192.0.2.10"}
                if optional:
                    submitted["connection_details"] = optional
                submitted = form["data_schema"](submitted)
                with (
                    patch.object(flow, "async_set_unique_id", AsyncMock()),
                    patch.object(flow, "_abort_if_unique_id_configured"),
                    patch.object(
                        flow,
                        "_async_probe_approval_endpoint",
                        AsyncMock(return_value=candidate),
                    ),
                    patch.object(
                        flow,
                        "async_step_registration",
                        AsyncMock(return_value={"step_id": "registration"}),
                    ),
                    patch(
                        "custom_components.worlty_core.config_flow.async_read_hub_certificate",
                        AsyncMock(return_value=(target, "a" * 64)),
                    ) as read,
                ):
                    result = await flow.async_step_approval(submitted)
                self.assertEqual(result["step_id"], "registration")
                self.assertEqual(str(read.call_args.args[0]), "192.0.2.10")
                self.assertEqual(read.call_args.args[1], port)
                self.assertEqual(
                    flow._connection,
                    {
                        "host": "192.0.2.10",
                        "port": port,
                        "tls_hostname": "worlty-ddeeff.local",
                        **candidate,
                    },
                )

    async def test_r09_removing_and_readding_an_entity_cannot_restore_its_old_state(
        self,
    ):
        """Retain absence until a new observation arrives for the returning entity."""
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 80})
        removed = page(delta=True)
        removed["rm"] = {"me": [{"id": ENTITY, "rv": 11}]}
        removed["pc"]["me"] = removed["sc"]["me"] = 1
        removed["rev"]["me"] = 11
        removed["cnt"] = removed["tc"] = 1
        await self.deliver(removed)
        self.assertNotIn(ENTITY, self.hub.model.entities)
        await self.deliver(page(metadata=[entity(caps, rv=12)], delta=True))
        self.assertEqual(self.values(), {})
        await self.deliver(
            page(observations=[state({"1": 0, "2": 35}, 13)], delta=True)
        )
        self.assertEqual(self.values(), {"v": False, "br": 35})

    async def test_r06_r07_confirmations_for_away_and_write_only_brightness(self):
        """Confirm write-only fields without inventing reads or retaining away."""
        away = {"1": POWER, "5": {"vt": 3, "ac": 3, "ev": [1, 6]}}
        await self.seed(away, {"1": 0, "5": 6}, kind=8, klass=1)
        self.reply = (11, {"1": 1}, "confirmed")
        await WorltyClimate(self.hub, ENTITY).async_turn_on()
        self.assertEqual(self.sent[-1]["cp"], {"1": 1})
        self.assertEqual(self.values(), {"v": True})
        self.reply = (12, {"1": 0, "5": 6}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": True, "m": 6})
        self.assertEqual(self.values()["m"], 6)
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed({"1": POWER, "2": {**PERCENT, "ac": 2}}, {"1": 0})
        self.reply = (11, {"1": 1}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": True, "br": 40})
        self.assertEqual(self.sent[-1]["cp"], {"1": 1, "2": 40})
        self.assertEqual(self.values(), {"v": True})

    async def test_r08_declared_controls_and_hot_water(self):
        """Check exact commands for every affected light, climate, cover and fan path."""
        for minimum in (0, 10, 20, 30, 40):
            self.hub._device_sync.__init__(self.hub.model)
            await self.seed(
                {"1": POWER, "2": {**PERCENT, "mn": minimum, "st": 10}},
                {"1": 1, "2": minimum or 10},
            )
            light = WorltyLight(self.hub, ENTITY)
            for level in range(minimum or 10, 101, 10):
                with self.subTest(minimum=minimum, level=level):
                    self.hub.model.entities[ENTITY].state["br"] = level
                    self.reply = (
                        11 + len(self.sent),
                        {"1": 1, "2": level},
                        "confirmed",
                    )
                    await light.async_turn_on(brightness=light.brightness)
                    self.assertEqual(self.sent[-1]["cp"], {"1": 1, "2": level})
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed(
            {
                "1": POWER,
                "5": {"vt": 3, "ac": 1, "ev": [2, 3]},
                "6": {"vt": 3, "ac": 3, "ev": [0, 3]},
            },
            {"1": 1, "5": 2},
            kind=8,
        )
        climate = WorltyClimate(self.hub, ENTITY)
        self.assertEqual(climate.hvac_mode, HVACMode.COOL)
        self.assertEqual(climate.hvac_modes, [HVACMode.OFF])
        with self.assertRaises(ServiceValidationError):
            await climate.async_set_hvac_mode(HVACMode.AUTO)
        self.reply = (11, {"1": 0}, "confirmed")
        await climate.async_set_fan_mode("off")
        self.assertEqual(self.sent[-1]["cp"], {"1": 0})
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed({"16": {**PERCENT, "mn": 10, "mx": 90}}, {"16": 40}, kind=9)
        cover = WorltyCover(self.hub, ENTITY)
        self.assertEqual(cover.supported_features, CoverEntityFeature.SET_POSITION)
        with self.assertRaises(ServiceValidationError):
            await cover.async_open_cover()
        caps = {"16": PERCENT, "57": {"vt": 3, "ac": 2, "ev": [1, 2]}}
        await self.deliver(page(metadata=[entity(caps, rv=11, kind=9)], delta=True))
        self.reply = (11, {}, "confirmed")
        await cover.async_open_cover()
        self.assertEqual(self.sent[-1]["cp"], {"57": 1})
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed(
            {"1": {**POWER, "ac": 1}, "58": {**PERCENT, "mx": 95, "st": 5}},
            {"1": 1, "58": 35},
            kind=6,
        )
        fan = WorltyFan(self.hub, ENTITY)
        for value in (35, 0, 100):
            expected = min(value, 95)
            self.reply = (11 + len(self.sent), {"58": expected}, "confirmed")
            await fan.async_set_percentage(value)
            self.assertEqual(self.sent[-1]["cp"], {"58": expected})
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed({"1": POWER, "13": POWER}, {"1": 0, "13": 0}, kind=8, klass=1)
        self.reply = (11, {"13": 1}, "confirmed")
        await self.hub.async_set_input_value(ENTITY, 13, True)
        self.assertEqual(self.sent[-1]["cp"], {"13": 1})

    async def test_r07_filter_reset_only_sends_the_trigger(self):
        """Retain existing switch IDs while only allowing a one-shot reset."""
        await self.seed({"50": {"vt": 1, "ac": 2}}, {}, kind=7, klass=11)
        with self.assertRaises(ServiceValidationError):
            await self.hub.async_set_input_value(ENTITY, 50, False)
        self.assertEqual(self.sent, [])
        self.reply = (11, {}, "confirmed")
        await self.hub.async_set_input_value(ENTITY, 50, True)
        self.assertEqual([item["cp"] for item in self.sent], [{"50": 1}])

    async def test_r10_real_event_revisions_and_replacement_confirmation(self):
        """Ignore idle, absent, baseline and replacement events but keep repeated presses."""
        caps = {
            "17": {"vt": 8, "ac": 1, "ed": 3, "ev": [0, 1, 7]},
            "10": {"vt": 2, "ac": 1},
        }
        await self.seed(caps, {"17": 1}, kind=5, klass=2)
        event = WorltyEvent(self.hub, ENTITY)
        event._trigger_event = Mock()
        event.async_write_ha_state = Mock()
        self.hub.add_model_listener(event._handle_model_change)
        for revision, values in (
            (11, {"17": 0}),
            (12, {}),
            (13, {"17": 7}),
            (14, {"17": 7}),
        ):
            await self.deliver(page(observations=[state(values, revision)], delta=True))
        self.assertEqual(
            [c.args for c in event._trigger_event.call_args_list],
            [("triggered", {"value": 7}), ("triggered", {"value": 7})],
        )
        await self.deliver(
            page(
                devices=[device(rv=15, native="Yg")],
                observations=[state({"17": 7}, 15)],
                delta=True,
            )
        )
        await self.deliver(page(observations=[state({"17": 7}, 16)], delta=True))
        self.assertEqual(event._trigger_event.call_count, 2)
        self.assertTrue(
            self.hub.async_confirm_control_source(
                ENTITY, self.hub.control_source_replacements()[ENTITY]
            )
        )
        await self.deliver(page(observations=[state({"17": 7}, 17)], delta=True))
        self.assertEqual(event._trigger_event.call_count, 3)

    async def test_r07_filter_and_hot_water_declared_boolean_choices(self):
        """Expose the filter action and reject every disallowed boolean."""
        from custom_components.worlty_core.button import WorltyFilterResetButton
        from custom_components.worlty_core.model import projected_entity_ids

        reset = {"50": {"vt": 1, "ac": 3, "ev": [1]}}
        await self.seed(reset, {}, kind=7, klass=11)
        resource = self.hub.model.entities[ENTITY]
        projection = projected_entity_ids("hub-test", resource)
        self.assertEqual(set(projection.values()), {"button", "switch"})
        button = WorltyFilterResetButton(self.hub, ENTITY, 50)
        self.reply = (11, {}, "confirmed")
        await button.async_press()
        await self.deliver(
            page(
                metadata=[
                    entity(
                        {"50": {"vt": 1, "ac": 2, "ev": [0]}}, rv=12, kind=7, klass=11
                    )
                ],
                delta=True,
            )
        )
        with self.assertRaises(ServiceValidationError):
            await self.hub.async_set_input_value(ENTITY, 50, True)
        self.assertEqual([item["cp"] for item in self.sent], [{"50": 1}])
        self.hub._device_sync.__init__(self.hub.model)
        for allowed in (0, 1):
            with self.subTest(allowed=allowed):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed({"13": {**POWER, "ev": [allowed]}}, {}, kind=8, klass=1)
                with self.assertRaises(ServiceValidationError):
                    await self.hub.async_set_input_value(ENTITY, 13, not bool(allowed))
                self.reply = (11, {"13": allowed}, "confirmed")
                await self.hub.async_set_input_value(ENTITY, 13, bool(allowed))
                self.assertEqual(self.sent[-1]["cp"], {"13": allowed})

    async def test_r10_undeclared_event_domain_and_real_zero(self):
        """Reject a fabricated event code and retain valid security event zero."""
        bogus = {"17": {"vt": 3, "ac": 1, "ed": 999, "ev": [99]}}
        await self.seed(bogus, {}, kind=5, klass=1)
        event = WorltyEvent(self.hub, ENTITY)
        event._trigger_event = Mock()
        event.async_write_ha_state = Mock()
        self.hub.add_model_listener(event._handle_model_change)
        await self.deliver(page(observations=[state({"17": 99}, 11)], delta=True))
        self.assertEqual(event._trigger_event.call_count, 0)
        valid = {"17": {"vt": 3, "ac": 1, "ed": 2, "ev": [0, 1]}}
        await self.deliver(
            page(
                metadata=[entity(valid, rv=12, kind=5, klass=1)],
                observations=[state({"17": 0}, 12)],
                delta=True,
            )
        )
        self.assertEqual(
            event._trigger_event.call_args.args, ("triggered", {"value": 0})
        )

    async def test_r10_translation_keys_match(self):
        """Keep translated error names and placeholders parallel."""
        folder = (
            Path(__file__).parents[1] / "custom_components/worlty_core/translations"
        )

        def keys(node, prefix=()):
            if isinstance(node, dict):
                return {
                    path: placeholders
                    for key, value in node.items()
                    for path, placeholders in keys(value, prefix + (key,)).items()
                }
            return {prefix: set(re.findall(r"\{([^{}]+)\}", node))}

        self.assertEqual(
            keys(json.loads((folder / "en.json").read_text(encoding="utf8"))),
            keys(json.loads((folder / "ko.json").read_text(encoding="utf8"))),
        )

    async def test_r05_late_results_use_the_original_registration(self):
        """Retain only genuine observations from the same registration after timeout."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "2": PERCENT}
        changes = {
            "type": {"tp": 4},
            "disable": {"en": False},
            "hide": {"vis": 0},
            "revoke": {"cp": {**caps, "1": {**POWER, "ac": 1}}},
            "unrelated": {"cp": {**caps, "2": {**PERCENT, "ac": 1}}},
        }
        for operation in ("remove", "A-B-A", "same", "rename", *changes):
            for late in (False, True):
                with self.subTest(operation=operation, late=late):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(caps, {"1": 0, "2": 30})
                    # Advance only this request's real deadline after the desired
                    # wire sequence. Avoid depending on container scheduling latency.
                    deadline = asyncio.timeout(10)
                    with patch(
                        "custom_components.worlty_core.protocol.asyncio", wraps=asyncio
                    ) as clock:
                        clock.timeout.return_value = deadline
                        task = asyncio.create_task(
                            self.hub.async_set_state(
                                ENTITY,
                                {"v": True}
                                if operation == "unrelated"
                                else {"v": True, "br": 80},
                            )
                        )
                        frame = await asyncio.wait_for(sent.get(), 3)
                    (item,) = frame["payload"]["it"]
                    self.assertEqual(item["id"], ENTITY)
                    self.assertEqual(
                        item["cp"],
                        {"1": 1} if operation == "unrelated" else {"1": 1, "2": 80},
                    )
                    if late:
                        self.assertFalse(task.done())
                        deadline.reschedule(0)
                        with self.assertRaises(HomeAssistantError) as failure:
                            await task
                        self.assertEqual(
                            failure.exception.translation_key, "hub_control_timeout"
                        )
                    if operation == "remove":
                        gone = page(delta=True)
                        gone["rm"] = {"me": [{"id": ENTITY, "rv": 11}]}
                        gone["cnt"] = gone["tc"] = gone["sc"]["me"] = gone["pc"][
                            "me"
                        ] = 1
                        gone["rev"]["me"] = 11
                        await self.deliver(gone)
                        await self.deliver(
                            page(metadata=[entity(caps, rv=12)], delta=True)
                        )
                    elif operation == "A-B-A":
                        for rev, native in ((11, "Yg"), (12, "YQ")):
                            await self.deliver(
                                page(
                                    devices=[device(rv=rev, native=native)], delta=True
                                )
                            )
                    elif operation in changes:
                        modified = {**entity(caps, rv=11), **changes[operation]}
                        await self.deliver(page(metadata=[modified], delta=True))
                        await self.deliver(
                            page(metadata=[entity(caps, rv=12)], delta=True)
                        )
                    elif operation == "rename":
                        await self.deliver(
                            page(
                                devices=[{**device(rv=12), "nm": "Kitchen"}], delta=True
                            )
                        )
                    result = {
                        "t": "platform_update",
                        "contract": "PadDeviceControlResult",
                        "rid": frame["rid"],
                        "payload": {
                            "rsn": "confirmed",
                            "d": {
                                "ep": EPOCH,
                                "st": {
                                    "ent": [
                                        {
                                            **state({"1": 1, "2": 80}, 13),
                                            "rid": item["rid"],
                                        }
                                    ]
                                },
                            },
                        },
                    }
                    before = self.values().copy()
                    await client._async_handle_control(result)
                    changed = operation in (
                        "remove",
                        "A-B-A",
                        "type",
                        "disable",
                        "hide",
                        "revoke",
                    )
                    if not late and changed:
                        self.assertFalse(task.done())
                        deadline.reschedule(0)
                        with self.assertRaises(HomeAssistantError) as failure:
                            await task
                        self.assertEqual(
                            failure.exception.translation_key, "hub_control_timeout"
                        )
                    elif not late:
                        await task
                    self.assertEqual(
                        self.values(), before if changed else {"v": True, "br": 80}
                    )
                    self.assertTrue(sent.empty())
                    self.assertFalse(client._pending)

    async def test_r08_sparse_levels_and_read_only_fallback(self):
        """Use positive allowed ordinals and retain a separate readable scale."""
        levels = {"vt": 2, "ac": 3, "mn": 0, "mx": 10, "st": 2, "ev": [0, 2, 6, 10]}
        await self.seed({"1": POWER, "31": levels}, {"1": 1, "31": 6})
        light = WorltyLight(self.hub, ENTITY)
        self.assertEqual(light.brightness, 168)
        for percent, level in (
            (1, 2),
            (33, 2),
            (35, 6),
            (66, 6),
            (70, 10),
            (100, 10),
            (0, 0),
        ):
            expected = {"1": 1, "31": level} if level else {"1": 0}
            self.reply = (11 + len(self.sent), expected, "confirmed")
            await light.async_turn_on(brightness=round(percent * 255 / 100))
            self.assertEqual(self.sent[-1]["cp"], expected)
        for access in (1, 3):
            caps = {
                "1": POWER,
                "2": {**PERCENT, "ac": 2},
                "31": {**levels, "ac": access},
            }
            await self.deliver(
                page(
                    metadata=[entity(caps, rv=30 + access)],
                    observations=[state({"1": 1, "31": 6}, 30 + access)],
                    delta=True,
                )
            )
            self.assertEqual(light.brightness, 168)
            self.reply = (31 + access, {"1": 1}, "confirmed")
            await light.async_turn_on(brightness=round(70 * 255 / 100))
            self.assertEqual(self.sent[-1]["cp"], {"1": 1, "2": 70})

    async def test_r08_percent_bounds_and_decimal_steps(self):
        """Round grid positions up and keep valid fractional values stable."""
        light = WorltyLight(self.hub, ENTITY)
        for descriptor, cases in (
            ({"mn": 20, "mx": 90, "st": 10}, ((21, 30), (25, 30), (35, 40), (100, 90))),
            ({"st": 2.5, "pr": 1}, ((25, 25), (26, 27.5), (27.5, 27.5), (98, 100))),
            ({"st": 10, "ev": [0, 20, 40, 70]}, ((21, 40), (50, 70), (100, 70))),
        ):
            with self.subTest(descriptor=descriptor):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(
                    {"1": POWER, "2": {**PERCENT, **descriptor}}, {"1": 1, "2": 40}
                )
                for percent, expected in cases:
                    self.reply = (
                        11 + len(self.sent),
                        {"1": 1, "2": expected},
                        "confirmed",
                    )
                    await light.async_turn_on(brightness=round(percent * 255 / 100))
                    self.assertEqual(self.sent[-1]["cp"], {"1": 1, "2": expected})

    async def test_r07_directional_power_controls(self):
        """Advertise and send only supported power directions for climate and light."""
        for access, directions in ((3, [0]), (3, [1]), (3, [0, 1]), (1, [0, 1])):
            with self.subTest(access=access, directions=directions):
                can_on = access == 3 and 1 in directions
                can_off = access == 3 and 0 in directions
                power = {**POWER, "ac": access, "ev": directions}
                caps = {
                    "1": power,
                    "3": PERCENT,
                    "5": {"vt": 3, "ac": 3, "ev": [1, 2, 6]},
                    "6": {"vt": 3, "ac": 3, "ev": [0, 3]},
                    "30": {"vt": 3, "ac": 3, "ev": [1]},
                }
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(caps, {"1": 1, "5": 2, "6": 3}, kind=8, klass=1)
                climate = WorltyClimate(self.hub, ENTITY)
                features = climate.supported_features
                self.assertEqual(climate.hvac_mode, HVACMode.COOL)
                self.assertEqual(climate.fan_mode, "low")
                self.assertEqual(HVACMode.OFF in climate.hvac_modes, can_off)
                self.assertEqual(HVACMode.COOL in climate.hvac_modes, can_on)
                self.assertEqual("off" in (climate.fan_modes or []), can_off)
                self.assertEqual("low" in (climate.fan_modes or []), can_on)
                for feature, allowed in (
                    (ClimateEntityFeature.TURN_OFF, can_off),
                    (ClimateEntityFeature.TURN_ON, can_on),
                    (ClimateEntityFeature.FAN_MODE, can_on or can_off),
                    (ClimateEntityFeature.TARGET_TEMPERATURE, can_on),
                    (ClimateEntityFeature.SWING_MODE, can_on),
                    (ClimateEntityFeature.PRESET_MODE, can_on),
                ):
                    self.assertEqual(bool(features & feature), allowed, feature)
                for action, args, allowed, expected in (
                    (
                        climate.async_set_hvac_mode,
                        {"hvac_mode": "cool"},
                        can_on,
                        {"1": 1, "5": 2},
                    ),
                    (
                        climate.async_set_temperature,
                        {"temperature": 24},
                        can_on,
                        {"1": 1, "3": 24},
                    ),
                    (
                        climate.async_set_fan_mode,
                        {"fan_mode": "off"},
                        can_off,
                        {"1": 0},
                    ),
                    (
                        climate.async_set_fan_mode,
                        {"fan_mode": "low"},
                        can_on,
                        {"1": 1, "6": 3},
                    ),
                    (climate.async_turn_off, {}, can_off, {"1": 0}),
                    (climate.async_turn_on, {}, can_on, {"1": 1}),
                ):
                    mark = len(self.sent)
                    if allowed:
                        self.reply = (11 + mark, expected, "confirmed")
                        await action(**args)
                        self.assertEqual(self.sent[-1]["cp"], expected)
                    else:
                        with self.assertRaises(ServiceValidationError):
                            await action(**args)
                    self.assertEqual(len(self.sent), mark + int(allowed))
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed({"1": power, "2": PERCENT}, {"1": 1, "2": 40})
                light = WorltyLight(self.hub, ENTITY)
                self.assertEqual(
                    ColorMode.BRIGHTNESS in light.supported_color_modes, can_on
                )
                for brightness, allowed, expected in (
                    (0, can_off, {"1": 0}),
                    (128, can_on, {"1": 1, "2": 50}),
                ):
                    mark = len(self.sent)
                    if allowed:
                        self.reply = (11 + mark, expected, "confirmed")
                        await light.async_turn_on(brightness=brightness)
                        self.assertEqual(self.sent[-1]["cp"], expected)
                    else:
                        with self.assertRaises(ServiceValidationError):
                            await light.async_turn_on(brightness=brightness)
                    self.assertEqual(len(self.sent), mark + int(allowed))

    async def test_r10_class_and_event_domain_must_agree(self):
        """Limit class zero to generic, elevator and interphone domains."""
        for value_type in (3, 8):
            for klass, domain, value, allowed in (
                (0, 2, 0, False),
                (0, 40, 0, False),
                (99, 2, 0, False),
                (99, 40, 0, False),
                (99, 1, 1, False),
                (1, 2, 0, True),
                (4, 40, 0, True),
                (0, 1, 1, True),
                (0, 26, 3, True),
                (0, 27, 1, True),
                (2, 3, 0, False),
                (2, 3, 7, True),
            ):
                with self.subTest(klass=klass, domain=domain, vt=value_type):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(
                        {
                            "17": {
                                "vt": value_type,
                                "ac": 1,
                                "ed": domain,
                                "ev": [value],
                            }
                        },
                        {"17": value},
                        kind=5,
                        klass=klass,
                    )
                    event = WorltyEvent(self.hub, ENTITY)
                    event._trigger_event = Mock()
                    event.async_write_ha_state = Mock()
                    unsubscribe = self.hub.add_model_listener(
                        event._handle_model_change
                    )
                    try:
                        await self.deliver(
                            page(observations=[state({"17": value}, 11)], delta=True)
                        )
                        self.assertEqual(event._trigger_event.call_count, int(allowed))
                    finally:
                        unsubscribe()

    async def test_r07_power_revocation_before_send_and_recovery(self):
        """A queued request never becomes valid again when its direction returns."""
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 0, "2": 30})
        async with self.hub._client._send_lock:
            task = asyncio.create_task(
                self.hub.async_set_state(ENTITY, {"v": True, "br": 70})
            )
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            for revision, directions in ((11, [0]), (12, [0, 1])):
                changed = {**caps, "1": {**POWER, "ev": directions}}
                await self.deliver(
                    page(metadata=[entity(changed, rv=revision)], delta=True)
                )

        with self.assertRaises(HomeAssistantError) as failure:
            await task
        self.assertEqual(failure.exception.translation_key, "hub_control_changed")
        self.assertEqual(self.sent, [])
        self.reply = (13, {"1": 1, "2": 70}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": True, "br": 70})
        self.assertEqual([item["cp"] for item in self.sent], [{"1": 1, "2": 70}])

    async def test_r02_removal_preserves_fresher_power_but_blocks_deleted_color(self):
        """Apply deletion only to earlier observations, then accept a later color."""
        caps = {"1": POWER, "54": {"vt": 2, "ac": 3, "mn": 2000, "mx": 6500, "st": 1}}
        await self.seed(caps, {"1": 0})

        async def interleave():
            row = state({"1": 1}, 12)
            self.hub._device_sync.observe(EPOCH, row)
            deletion = page(delta=True)
            deletion["rm"] = {"se": [{"id": ENTITY, "rv": 11}]}
            deletion["cnt"] = deletion["tc"] = deletion["pc"]["se"] = deletion["sc"][
                "se"
            ] = 1
            deletion["rev"]["se"] = 11
            await self.deliver(deletion)

        self.before_reply = interleave
        self.reply = (11, {"54": 4200}, "confirmed")
        with self.assertRaises(HomeAssistantError) as failure:
            await self.hub.async_set_state(ENTITY, {"color_temperature": 4200})
        self.assertEqual(failure.exception.translation_key, "hub_control_unconfirmed")
        self.assertEqual(self.values(), {"v": True})
        self.before_reply = None
        self.reply = (13, {"54": 4200}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"color_temperature": 4200})
        self.assertEqual(self.values()["color_temperature"], 4200)
        self.assertTrue(self.values()["v"])

    async def test_r07_fan_power_directions_and_independent_speed(self):
        """Only offer speed and presets permitted by the writable power directions."""
        for access, directions in ((3, [0]), (3, [1]), (3, [0, 1]), (1, [0])):
            with self.subTest(access=access, directions=directions):
                self.hub._device_sync.__init__(self.hub.model)
                caps = {
                    "1": {**POWER, "ac": access, "ev": directions},
                    "14": {"vt": 3, "ac": 3, "ev": [0, 1, 2]},
                    "15": {"vt": 3, "ac": 3, "ev": [1, 2, 3]},
                }
                await self.seed(caps, {"1": 1, "14": 1, "15": 2}, kind=6)
                fan = WorltyFan(self.hub, ENTITY)
                can_on = access == 3 and 1 in directions
                can_off = access == 3 and 0 in directions
                speed = can_on or access == 1
                features = fan.supported_features
                self.assertEqual(bool(features & FanEntityFeature.SET_SPEED), speed)
                self.assertEqual(bool(features & FanEntityFeature.TURN_ON), can_on)
                self.assertEqual(bool(features & FanEntityFeature.TURN_OFF), can_off)
                self.assertEqual("auto" in (fan.preset_modes or ()), can_on)
                self.assertEqual("off" in (fan.preset_modes or ()), can_off)
                self.assertEqual(fan.percentage, 66)
                for args, allowed, expected in (
                    (
                        {"percentage": 70},
                        speed,
                        {"1": 1, "15": 3} if can_on else {"15": 3},
                    ),
                    ({"preset_mode": "auto"}, can_on, {"1": 1, "14": 2}),
                    ({"preset_mode": "off"}, can_off, {"1": 0}),
                    ({"percentage": 0}, can_off, {"1": 0}),
                ):
                    count = len(self.sent)
                    if allowed:
                        self.reply = (11 + count, expected, "confirmed")
                        await fan.async_turn_on(**args)
                        self.assertEqual(self.sent[-1]["cp"], expected)
                    else:
                        with self.assertRaises(ServiceValidationError):
                            await fan.async_turn_on(**args)
                    self.assertEqual(len(self.sent), count + int(allowed))

    async def test_r10_explicit_invalid_event_schema_is_not_an_omission(self):
        """Only absent legacy keys may use class defaults."""
        for klass, fields, value, allowed in (
            (1, {"ed": "999"}, 0, False),
            (1, {"ed": None}, 0, False),
            (2, {"ed": 3, "ev": "invalid"}, 7, False),
            (2, {"ed": 3, "ev": [7, "invalid"]}, 7, False),
            (2, {"ed": 3, "ev": []}, 7, False),
            (2, {}, 7, True),
            (1, {}, 0, True),
            (4, {}, 0, True),
        ):
            with self.subTest(klass=klass, fields=fields):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(
                    {"17": {"vt": 8, "ac": 1, **fields}}, {}, kind=5, klass=klass
                )
                event = WorltyEvent(self.hub, ENTITY)
                event._trigger_event = Mock()
                event.async_write_ha_state = Mock()
                unsubscribe = self.hub.add_model_listener(event._handle_model_change)
                try:
                    await self.deliver(
                        page(observations=[state({"17": value}, 11)], delta=True)
                    )
                    self.assertEqual(event._trigger_event.call_count, int(allowed))
                finally:
                    unsubscribe()

    def use_local_client(self):
        """Run the production Local request and control handlers against a queue."""
        sent = asyncio.Queue()
        client = WorltyLocalClient(
            object(),
            host="192.0.2.1",
            port=4433,
            tls_hostname="hub.local",
            expected_pin="a" * 64,
            expected_target_id="AABBCCDDEEFF",
            expected_device_id="hub-test",
            binding_generation="0000000000000001",
            identity=object(),
            message_handler=self.hub._async_handle_message,
        )
        client._websocket = SimpleNamespace(closed=False, send_json=sent.put)
        client.granted_scope_mask = 3
        client.granted_scopes = ("observe", "control")
        self.hub._client = client
        self.hub._create_owned_task = lambda coroutine, name: asyncio.create_task(
            coroutine
        )
        return client, sent

    async def start_recovery(self, client, sent):
        """Drive a subscription error through the real query fallback."""
        self.hub._device_subscription_rid = "subscribe"
        self.hub._device_sync_completed = True
        await client._async_handle_control(
            {
                "t": "error",
                "code": 10,
                "request_id": "subscribe",
                "retryable": True,
            }
        )
        self.hub._device_transfer_timeout._callback()
        query = await asyncio.wait_for(sent.get(), 3)
        self.assertEqual(query["contract"], "PadDeviceSyncQuery")
        self.assertNotEqual(query["rid"], "subscribe")
        self.assertFalse(self.hub.connected)
        return query["rid"], self.hub._device_resync_task

    @staticmethod
    def split_page(frame):
        """Keep all transfer totals intact while splitting metadata and observations."""
        first, last = copy.deepcopy(frame), copy.deepcopy(frame)
        first["st"] = {"ent": [], "dev": []}
        last["md"] = {"ent": [], "dev": [], "vw": []}
        first.update(fin=False, nc="second")
        for part in (first, last):
            part["pc"] = {
                key: len(part[section][collection])
                for key, (section, collection) in KEYS.items()
            }
            part["cnt"] = sum(part["pc"].values())
        return first, last

    async def send_page(self, client, rid, frame):
        """Deliver an actual Local envelope to the reader callback."""
        await client._async_handle_control(
            {
                "t": "platform_update",
                "rid": rid,
                "contract": "PadDeviceSyncPage",
                "payload": frame,
            }
        )

    async def test_s1_interleaved_recovery_pages(self):
        """Keep the first subscription change before, between or after query pages."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "2": PERCENT}
        for delta in (True, False):
            for timing in ("split", "before", "between", "after"):
                with self.subTest(delta=delta, timing=timing):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(caps, {"1": 0, "2": 0})
                    rid, task = await self.start_recovery(client, sent)
                    snapshot = page(
                        metadata=[entity(caps)],
                        devices=[device()],
                        observations=[state({"1": 0, "2": 0}, 11)],
                    )
                    first, last = self.split_page(snapshot)
                    update = page(
                        delta=delta,
                        metadata=[] if delta else [entity(caps)],
                        devices=[] if delta else [device()],
                        observations=[state({"1": 1, "2": 55}, 12)],
                    )
                    update["sid"] = "2" * 32
                    part, tail = self.split_page(update)
                    if timing == "before":
                        await self.send_page(client, "subscribe", update)
                    await self.send_page(client, rid, first)
                    cursor = await asyncio.wait_for(sent.get(), 3)
                    self.assertEqual(
                        (cursor["rid"], cursor["payload"]), (rid, {"cur": "second"})
                    )
                    await self.send_page(client, "foreign", update)
                    if timing in ("between", "split"):
                        await self.send_page(
                            client, "subscribe", part if timing == "split" else update
                        )
                    self.assertFalse(self.hub.connected)
                    self.assertEqual(self.hub.model.entities[ENTITY].state_revision, 10)
                    with self.assertRaises(HomeAssistantError):
                        await self.hub.async_set_state(ENTITY, {"v": True})
                    await self.send_page(client, rid, last)
                    if timing == "split":
                        partial_connected = self.hub.connected
                        await self.send_page(client, "subscribe", tail)
                    elif timing == "after":
                        await self.send_page(client, "subscribe", update)
                    await asyncio.wait_for(task, 3)
                    if timing == "split":
                        self.assertFalse(partial_connected)
                    self.assertTrue(sent.empty())
                    self.assertTrue(self.hub.connected)
                    self.assertFalse(self.hub._device_reconnect.is_set())
                    self.assertEqual(self.hub.model.entities[ENTITY].state_revision, 12)
                    self.assertEqual(self.values(), {"v": True, "br": 55})

    async def test_s1_recovery_error_retires_buffered_pages(self):
        """A failed recovery cannot authorize buffered state in another session."""
        client, sent = self.use_local_client()
        caps = {"1": POWER}
        await self.seed(caps, {"1": 0})
        rid, task = await self.start_recovery(client, sent)
        await self.send_page(
            client, "subscribe", page(delta=True, observations=[state({"1": 1}, 20)])
        )
        await client._async_handle_control({"t": "error", "request_id": rid, "code": 8})
        await asyncio.wait_for(task, 3)
        self.assertFalse(self.hub.connected)
        self.assertTrue(self.hub._device_reconnect.is_set())
        self.assertTrue(sent.empty())
        setup = asyncio.create_task(self.hub._async_full_device_sync())
        new = await asyncio.wait_for(sent.get(), 3)
        baseline = page(
            metadata=[entity(caps)],
            devices=[device()],
            observations=[state({"1": 0}, 11)],
        )
        await self.send_page(client, rid, baseline)
        self.assertFalse(self.hub.connected)
        await self.send_page(client, new["rid"], baseline)
        await asyncio.wait_for(setup, 3)
        await self.send_page(
            client, "subscribe", page(delta=True, observations=[state({"1": 1}, 21)])
        )
        self.assertTrue(self.hub.connected)
        self.assertFalse(self.values()["v"])
        self.assertEqual(self.hub.model.entities[ENTITY].state_revision, 11)

    async def test_s1_interrupted_subscription_during_recovery(self):
        """An incomplete or rejected stream keeps old controls closed."""
        client, sent = self.use_local_client()
        caps = {"1": POWER}
        await self.seed(caps, {"1": 0})
        rid, task = await self.start_recovery(client, sent)
        first, last = self.split_page(
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 0}, 11)],
            )
        )
        await self.send_page(client, rid, first)
        await asyncio.wait_for(sent.get(), 3)
        await self.send_page(
            client, "subscribe", page(delta=True, observations=[state({"1": 1}, 12)])
        )
        await client._async_handle_control(
            {"t": "error", "request_id": "subscribe", "code": 27, "retryable": True}
        )
        await self.send_page(client, rid, last)
        await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.hub.connected)
        self.assertTrue(self.hub._device_reconnect.is_set())
        self.assertTrue(sent.empty())

    async def deliver_control(
        self, client, request, version, values, reason="confirmed"
    ):
        """Reply once using the matching outer and inner IDs."""
        (item,) = request["payload"]["it"]
        row = {**state(copy.deepcopy(values), version, item["id"]), "rid": item["rid"]}
        await client._async_handle_control(
            {
                "t": "platform_update",
                "rid": request["rid"],
                "contract": "PadDeviceControlResult",
                "payload": {
                    "rsn": reason,
                    "d": {"ep": EPOCH, "st": {"ent": [row]}},
                },
            }
        )

    async def test_s2_away_and_on_confirm_independently(self):
        """Resolve both commands even if one waiter runs after another response."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "5": {"vt": 3, "ac": 3, "ev": [1, 6]}}
        for reverse in (False, True):
            for gap in (0, 2):
                for version in (12, 13):
                    for mode in (False, True):
                        with self.subTest(
                            reverse=reverse, gap=gap, version=version, mode=mode
                        ):
                            self.hub._device_sync.__init__(self.hub.model)
                            await self.seed(caps, {"1": 1, "5": 1}, kind=8, klass=1)
                            climate = WorltyClimate(self.hub, ENTITY)
                            away = asyncio.create_task(
                                climate.async_set_preset_mode("away")
                            )
                            first = await asyncio.wait_for(sent.get(), 3)
                            on = asyncio.create_task(climate.async_turn_on())
                            second = await asyncio.wait_for(sent.get(), 3)
                            self.assertEqual(
                                first["payload"]["it"][0]["cp"], {"1": 1, "5": 6}
                            )
                            self.assertEqual(second["payload"]["it"][0]["cp"], {"1": 1})
                            replies = [
                                (first, 11, {"1": 0, "5": 6}),
                                (
                                    second,
                                    version,
                                    {"1": 1, "5": 1} if mode else {"1": 1},
                                ),
                            ]
                            if reverse:
                                replies.reverse()
                            await self.deliver_control(client, *replies[0])
                            for _ in range(gap):
                                await asyncio.sleep(0)
                            await self.deliver_control(client, *replies[1])
                            outcomes = await asyncio.gather(
                                away, on, return_exceptions=True
                            )
                            self.assertEqual(outcomes, [None, None])
                            self.assertEqual(
                                self.values(),
                                {"v": True, "m": 1} if mode else {"v": True},
                            )
                            self.assertEqual(
                                climate.preset_mode, "none" if mode else None
                            )
                            self.assertTrue(sent.empty())
                            await self.send_page(
                                client,
                                "subscribe",
                                page(
                                    delta=True,
                                    observations=[state({"1": 0, "5": 6}, 14)],
                                ),
                            )
                            self.assertEqual(climate.preset_mode, "away")

    async def test_s2_display_cleanup_does_not_create_a_mode_observation(self):
        """Do not synthesize a mode revision when a newer power hides away."""
        caps = {"1": POWER, "5": {"vt": 3, "ac": 3, "ev": [1, 6]}}
        await self.seed(caps, {"1": 0, "5": 6}, kind=8, klass=1)
        self.reply = (13, {"1": 1}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": True})
        self.assertEqual(self.values(), {"v": True})
        sync = self.hub._device_sync
        self.assertEqual(sync.model.records["se", ENTITY].row["st"]["5"], 6)
        self.assertEqual(sync.model.records["se", ENTITY].versions["5"], 10)
        self.reply = (14, {"1": 0}, "confirmed")
        await self.hub.async_set_state(ENTITY, {"v": False})
        self.assertEqual(self.values(), {"v": False})

    async def test_s5_fan_declared_percentage_choices(self):
        """Snap upward to a writable percent, never to an undeclared step."""
        for access, directions in ((1, [0, 1]), (3, [0, 1]), (3, [1]), (3, [0])):
            for choices, expected in (
                ([0, 50, 100], [50, 50, 50, 50, 50, 100, 100, 100, 100, 100]),
                ([0, 20, 60, 100], [20, 20, 60, 60, 60, 60, 100, 100, 100, 100]),
                (None, [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]),
            ):
                with self.subTest(
                    access=access, directions=directions, choices=choices
                ):
                    self.hub._device_sync.__init__(self.hub.model)
                    percent = {**PERCENT, "st": 10}
                    if choices is not None:
                        percent["ev"] = choices
                    caps = {
                        "1": {**POWER, "ac": access, "ev": directions},
                        "58": percent,
                        "14": {"ac": 3, "vt": 3, "ev": [0, 1, 2]},
                    }
                    await self.seed(caps, {"1": 1, "58": expected[0]}, kind=6)
                    fan = WorltyFan(self.hub, ENTITY)
                    self.assertEqual(fan.speed_count, len(set(expected)))
                    for value, goal in zip(range(10, 101, 10), expected, strict=True):
                        count = len(self.sent)
                        if access == 3 and 1 not in directions:
                            with self.assertRaises(ServiceValidationError):
                                await fan.async_set_percentage(value)
                            self.assertEqual(count, len(self.sent))
                            continue
                        wire = {"1": 1, "58": goal} if access == 3 else {"58": goal}
                        for requested in (value, goal):
                            self.reply = (11 + len(self.sent), wire, "confirmed")
                            await fan.async_set_percentage(requested)
                            self.assertEqual(self.sent[-1]["cp"], wire)
                            self.assertEqual(fan.percentage, goal)
                        self.assertEqual(count + 2, len(self.sent))
                    if access == 3 and 1 in directions:
                        self.reply = (
                            11 + len(self.sent),
                            {"1": 1, "14": 2},
                            "confirmed",
                        )
                        await fan.async_turn_on(percentage=30, preset_mode="auto")
                        self.assertEqual(self.sent[-1]["cp"], {"1": 1, "14": 2})
                    if 0 in directions:
                        off = {"1": 0} if access == 3 else {"58": 0}
                        self.reply = (11 + len(self.sent), off, "confirmed")
                        await fan.async_set_percentage(0)
                        self.assertEqual(self.sent[-1]["cp"], off)
                    else:
                        with self.assertRaises(ServiceValidationError):
                            await fan.async_set_percentage(0)

    async def test_s1_subscription_between_expiry_and_query_start(self):
        """Queue the original subscription before the fallback task starts."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 0, "2": 0})
        await client._async_handle_control(
            {
                "t": "error",
                "code": 10,
                "request_id": "subscribe",
                "retryable": True,
            }
        )
        self.hub._device_transfer_timeout._callback()
        await self.send_page(
            client,
            "subscribe",
            page(delta=True, observations=[state({"1": 1, "2": 55}, 12)]),
        )
        self.assertFalse(self.hub.connected)
        query = await asyncio.wait_for(sent.get(), 3)
        await self.send_page(
            client,
            query["rid"],
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 0, "2": 0}, 11)],
            ),
        )
        await asyncio.wait_for(self.hub._device_resync_task, 3)
        self.assertEqual(self.values(), {"v": True, "br": 55})
        self.assertTrue(self.hub.connected)
        self.assertTrue(sent.empty())

    async def test_s1_failed_query_cannot_commit_an_immediate_late_page(self):
        """Ignore a stale result between a query rejection and waiter cleanup."""
        client, sent = self.use_local_client()
        caps = {"1": POWER}
        await self.seed(caps, {"1": 0})
        rid, task = await self.start_recovery(client, sent)
        await client._async_handle_control({"t": "error", "request_id": rid, "code": 8})
        await self.send_page(
            client,
            rid,
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 1}, 11)],
            ),
        )
        await asyncio.wait_for(task, 3)
        self.assertFalse(self.hub.connected)
        self.assertTrue(self.hub._device_reconnect.is_set())
        self.assertFalse(self.values()["v"])

    async def test_s1_incomplete_queued_transfer_requires_reconnect_on_expiry(self):
        """Do not enable control on the query alone when a subscription is partial."""
        client, sent = self.use_local_client()
        caps = {"1": POWER}
        await self.seed(caps, {"1": 0})
        rid, task = await self.start_recovery(client, sent)
        partial, _ = self.split_page(
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 1}, 12)],
            )
        )
        await self.send_page(client, "subscribe", partial)
        await self.send_page(
            client,
            rid,
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 0}, 11)],
            ),
        )
        await asyncio.wait_for(task, 3)
        self.assertFalse(self.hub.connected)
        self.assertIsNotNone(self.hub._device_transfer_timeout)
        self.hub._device_transfer_timeout._callback()
        self.assertTrue(self.hub._device_reconnect.is_set())
        self.assertFalse(self.hub.connected)
        self.assertTrue(sent.empty())

    async def test_s2_confirmed_command_is_settled_before_later_deletion(self):
        """A deletion after terminal receipt only changes the current model."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "5": {"vt": 3, "ac": 3, "ev": [1, 6]}}
        await self.seed(caps, {"1": 1, "5": 1}, kind=8, klass=1)
        command = asyncio.create_task(
            self.hub.async_set_state(ENTITY, {"v": True, "m": 6})
        )
        request = await asyncio.wait_for(sent.get(), 3)
        await self.deliver_control(client, request, 11, {"1": 0, "5": 6})
        removed = page(delta=True)
        removed["rm"] = {"se": [{"id": ENTITY, "rv": 12}]}
        removed["pc"]["se"] = removed["sc"]["se"] = 1
        removed["rev"]["se"] = 12
        removed["cnt"] = removed["tc"] = 1
        await self.send_page(client, "subscribe", removed)
        await command
        self.assertEqual(self.values(), {})
        self.assertTrue(sent.empty())

    async def test_s5_speed_actions_and_zero_permissions(self):
        """Respect limits, step, write access, and a missing zero in the allowlist."""
        caps = {
            "1": {**POWER, "ac": 1},
            "58": {**PERCENT, "st": 10, "ev": [100, 20, 60, 25, 110]},
        }
        await self.seed(caps, {"1": 1, "58": 20}, kind=6)
        fan = WorltyFan(self.hub, ENTITY)
        self.assertEqual(fan.speed_count, 3)
        for up, goal in ((True, 60), (True, 100), (False, 60), (False, 20)):
            self.reply = (11 + len(self.sent), {"58": goal}, "confirmed")
            await (fan.async_increase_speed() if up else fan.async_decrease_speed())
            self.assertEqual(self.sent[-1]["cp"], {"58": goal})
            self.assertEqual(fan.percentage, goal)
        with self.assertRaises(ServiceValidationError):
            await fan.async_set_percentage(0)
        caps["58"]["ac"] = 1
        await self.deliver(page(delta=True, metadata=[entity(caps, kind=6, rv=11)]))
        self.assertFalse(fan.supported_features & FanEntityFeature.SET_SPEED)
        with self.assertRaises(ServiceValidationError):
            await fan.async_set_percentage(60)
        self.assertEqual(len(self.sent), 4)

    async def test_s1_cross_epoch_queue_cannot_restore_control(self):
        """Never roll a recovery cut back to a different subscription epoch."""
        client, sent = self.use_local_client()
        caps = {"1": POWER}
        await self.seed(caps, {"1": 0})
        rid, task = await self.start_recovery(client, sent)
        first, last = self.split_page(
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 0}, 11)],
            )
        )
        await self.send_page(client, rid, first)
        await asyncio.wait_for(sent.get(), 3)
        other = page(
            metadata=[entity(caps)],
            devices=[device()],
            observations=[state({"1": 1}, 12)],
        )
        other["ep"] = "0000000000000002"
        await self.send_page(client, "subscribe", other)
        await self.send_page(client, rid, last)
        await asyncio.wait_for(task, 3)
        self.assertFalse(self.hub.connected)
        self.assertTrue(self.hub._device_reconnect.is_set())
        self.assertFalse(self.values()["v"])
        self.assertTrue(sent.empty())

    async def test_s2_late_away_does_not_block_a_real_same_version_mode(self):
        """A hidden older away must not prevent a genuine mode at the ON revision."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "5": {"vt": 3, "ac": 3, "ev": [1, 6]}}
        await self.seed(caps, {"1": 0, "5": 6}, kind=8, klass=1)
        on = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
        request = await asyncio.wait_for(sent.get(), 3)
        await self.deliver_control(client, request, 12, {"1": 1})
        await on
        self.assertEqual(self.values(), {"v": True})
        heat = asyncio.create_task(
            self.hub.async_set_state(ENTITY, {"v": True, "m": 1})
        )
        request = await asyncio.wait_for(sent.get(), 3)
        await self.deliver_control(client, request, 12, {"1": 1, "5": 1})
        await heat
        self.assertEqual(self.values(), {"v": True, "m": 1})
        conflict = asyncio.create_task(
            self.hub.async_set_state(ENTITY, {"v": True, "m": 6})
        )
        request = await asyncio.wait_for(sent.get(), 3)
        await self.deliver_control(client, request, 12, {"1": 0, "5": 6})
        with self.assertRaises(HomeAssistantError) as failure:
            await conflict
        self.assertEqual(failure.exception.translation_key, "hub_control_unconfirmed")
        self.assertEqual(self.values(), {"v": True, "m": 1})
        self.assertTrue(sent.empty())

    async def test_s2_on_reaffirmation_preserves_confirmed_heating(self):
        """Keep the observed action for all delivery orders and clear it on real transitions."""
        client, sent = self.use_local_client()
        caps = {
            "1": POWER,
            "5": {"vt": 3, "ac": 3, "ev": [1, 6]},
            "12": {"vt": 3, "ac": 1, "ev": [0, 1, 10]},
        }
        for order in permutations((11, 12, 13)):
            with self.subTest(order=order):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(caps, {"1": 1, "5": 1}, kind=8, klass=1)
                climate = WorltyClimate(self.hub, ENTITY)
                replies = {
                    11: ({"1": 1, "5": 6}, {"1": 0, "5": 6, "12": 10}),
                    12: ({"1": 1, "5": 1}, {"1": 1, "5": 1, "12": 1}),
                    13: ({"1": 1}, {"1": 1}),
                }
                calls = []
                requests = {}
                for revision, action in (
                    (11, climate.async_set_preset_mode("away")),
                    (12, climate.async_set_preset_mode("none")),
                    (13, climate.async_turn_on()),
                ):
                    calls.append(asyncio.create_task(action))
                    requests[revision] = await asyncio.wait_for(sent.get(), 3)
                    self.assertEqual(
                        requests[revision]["payload"]["it"][0]["cp"],
                        replies[revision][0],
                    )
                for revision in order:
                    await self.deliver_control(
                        client, requests[revision], revision, replies[revision][1]
                    )
                    if revision == 13 and 12 not in order[: order.index(13)]:
                        self.assertNotEqual(climate.hvac_action, "idle")
                self.assertEqual(
                    await asyncio.gather(*calls, return_exceptions=True), [None] * 3
                )
                self.assertTrue(sent.empty())
                self.assertEqual(self.values(), {"v": True, "m": 1, "a": 1})
                self.assertEqual(climate.hvac_action, "heating")
                for version, reported in ((14, {"1": 0}), (15, {"1": 1})):
                    task = asyncio.create_task(
                        self.hub.async_set_state(ENTITY, {"v": bool(reported["1"])})
                    )
                    request = await asyncio.wait_for(sent.get(), 3)
                    await self.deliver_control(client, request, version, reported)
                    await task
                    self.assertNotIn("a", self.values())

    def test_binding_generation_is_canonical_and_nonzero(self):
        """Check the common predicate independently of optional form defaults."""
        for value in ("0000000000000001", "ffffffffffffffff", "123456789abcdef0"):
            self.assertTrue(valid_binding_generation(value))
        for value in (
            None,
            1,
            True,
            "",
            "0" * 16,
            "a" * 15,
            "a" * 17,
            "A" * 16,
            "g" * 16,
            "a" * 16 + "\n",
        ):
            with self.subTest(value=value):
                self.assertFalse(valid_binding_generation(value))

    async def test_control_admission_preserves_error_priority(self):
        """Disconnected and forbidden calls precede target and field errors."""
        await self.seed({"1": POWER}, {"1": 1})
        operations = (
            (self.hub.async_set_state, (OTHER, {"unknown": True})),
            (self.hub.async_set_input_value, (OTHER, 50, False)),
            (self.hub.async_set_interphone_mode, (OTHER, 0, False)),
        )
        for connected, scopes, expected in (
            (False, (), "hub_disconnected"),
            (True, ("observe",), "hub_control_forbidden"),
            (True, ("observe", "control"), "hub_target_unavailable"),
        ):
            self.hub.connected = connected
            self.hub._client.granted_scopes = scopes
            for method, args in operations:
                with self.subTest(method=method.__name__, expected=expected):
                    with self.assertRaises(HomeAssistantError) as error:
                        await method(*args)
                    self.assertEqual(error.exception.translation_key, expected)
        await self.deliver(status_page(4, 11))
        with self.assertRaises(ServiceValidationError) as invalid:
            await self.hub.async_set_state(ENTITY, {"unknown": True})
        self.assertEqual(invalid.exception.translation_key, "hub_invalid_control")
        with self.assertRaises(HomeAssistantError) as unavailable:
            await self.hub.async_set_input_value(ENTITY, 50, False)
        self.assertEqual(
            unavailable.exception.translation_key, "hub_target_unavailable"
        )
        self.assertEqual(self.sent, [])

    async def test_fan_explicit_alias_uses_one_current_catalog(self):
        """Reuse one preset map across commands until the definition changes."""
        caps = {"1": POWER, "15": {"vt": 3, "ac": 3, "ev": [1, 2, 3, 4, 6]}}
        await self.seed(caps, {"1": 1, "15": 1}, kind=6)
        fan = WorltyFan(self.hub, ENTITY)
        with patch.object(
            fan, "_available_presets", wraps=fan._available_presets
        ) as lookup:
            for name, value in (
                ("auto_speed", 4),
                ("eco_speed", 6),
                ("auto", 4),
                ("eco", 6),
            ):
                self.reply = (11 + len(self.sent), {"1": 1, "15": value}, "confirmed")
                await fan.async_set_preset_mode(name)
                self.assertEqual(self.sent[-1]["cp"], {"1": 1, "15": value})
            lookup.assert_called_once_with()
            caps["15"]["ac"] = 1
            await self.deliver(page(metadata=[entity(caps, kind=6, rv=20)], delta=True))
            with self.assertRaises(ServiceValidationError):
                await fan.async_set_preset_mode("auto_speed")
            self.assertEqual(len(self.sent), 4)

    async def test_epoch_change_retires_one_control_generation(self):
        """Block a queued action through one-page and paginated epoch changes."""
        client, sent = self.use_local_client()
        caps = {"1": POWER}
        await self.seed(caps, {"1": 0})
        initial = self.hub._control_generation
        async with client._send_lock:
            task = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
            await asyncio.sleep(0)
            self.assertEqual(len(client._pending), 1)
            for offset, epoch in enumerate(("second", EPOCH), 1):
                frame = page(
                    metadata=[entity(caps)],
                    devices=[device()],
                    observations=[state({"1": 0})],
                )
                frame["ep"] = epoch
                if offset == 1:
                    await self.send_page(client, "subscribe", frame)
                else:
                    first, last = self.split_page(frame)
                    await self.send_page(client, "subscribe", first)
                    self.assertFalse(self.hub.connected)
                    self.assertEqual(self.hub._control_generation, initial + offset)
                    await self.send_page(client, "subscribe", last)
                self.assertEqual(self.hub._control_generation, initial + offset)
                self.assertTrue(self.hub.connected)
        with self.assertRaises(HomeAssistantError) as failure:
            await task
        self.assertEqual(failure.exception.translation_key, "hub_disconnected")
        self.assertTrue(sent.empty())
        self.assertFalse(client._pending)

    async def test_terminal_ac_reports_its_current_mode_and_temperature(self):
        """A verified receipt can report a different mode or omit the target."""
        caps = {
            "1": POWER,
            "3": {**PERCENT, "mn": 16, "mx": 30},
            "5": {"ac": 3, "vt": 3, "ev": [0, 2, 5]},
            "6": {"ac": 3, "vt": 3, "ev": [1, 3]},
        }
        for reason in ("confirmed", "confirmed_noop"):
            for observed in (
                {"1": 1, "3": 22, "5": 5, "6": 3},
                {"1": 1, "3": 22, "5": 2},
                {"1": 1},
            ):
                with self.subTest(reason=reason, observed=observed):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(caps, {"1": 0, "3": 22, "5": 0}, kind=8, klass=2)
                    self.reply = (11, observed, reason)
                    climate = WorltyClimate(self.hub, ENTITY)
                    before = len(self.sent)
                    await climate.async_set_temperature(temperature=25)
                    self.assertEqual(
                        [row["cp"] for row in self.sent[before:]], [{"1": 1, "3": 25.0}]
                    )
                    self.assertEqual(climate.native_target_temperature, 22)
                    if observed.get("5") == 5:
                        self.assertEqual(climate.hvac_mode, HVACMode.FAN_ONLY)
                        with self.assertRaises(ServiceValidationError):
                            await climate.async_set_temperature(temperature=25)
                        self.assertEqual(len(self.sent), before + 1)

    async def test_terminal_fan_uses_observed_speed(self):
        """Sleep may choose its own speed after HA requests medium speed."""
        caps = {
            "1": POWER,
            "14": {"vt": 3, "ac": 3, "ev": [1, 2, 3]},
            "15": {"vt": 3, "ac": 3, "ev": [1, 2, 3, 6]},
        }
        await self.seed(caps, {"1": 0, "14": 1, "15": 1}, kind=6)
        fan = WorltyFan(self.hub, ENTITY)
        self.reply = (11, {"1": 1, "14": 3, "15": 6}, "confirmed")
        await fan.async_turn_on(preset_mode="sleep", percentage=50)
        self.assertEqual(self.sent[-1]["cp"], {"1": 1, "14": 3, "15": 2})
        self.assertEqual(fan.preset_mode, "sleep")
        self.assertEqual(self.values()["speed"], 6)
        self.reply = (12, {"1": 1, "14": 1, "15": 2}, "confirmed")
        await fan.async_set_percentage(50)
        self.assertEqual(self.sent[-1]["cp"], {"1": 1, "15": 2})
        self.assertEqual(len(self.sent), 2)

    async def test_terminal_adjustments_use_actual_light_observations(self):
        """Do not infer the device's conversion formula in HA."""
        caps = {
            "1": POWER,
            "2": PERCENT,
            "32": {**PERCENT, "st": 10},
            "54": {**PERCENT, "mn": 2000, "mx": 6500},
        }
        await self.seed(caps, {"1": 1, "2": 40, "32": 20, "54": 3000})
        for revision, command, observed in (
            (11, {"v": True, "br": 30}, {"1": 0, "2": 29.9}),
            (12, {"color_temperature": 3000}, {"54": 3002}),
        ):
            with self.subTest(command=command):
                self.reply = (revision, observed, "confirmed")
                await self.hub.async_set_state(ENTITY, command)
                self.assertEqual(
                    self.sent[-1]["cp"],
                    {"1": 1, "2": 30} if revision == 11 else {"54": 3000},
                )
                self.assertEqual(self.values()["br"], 29.9)
                self.assertFalse(self.values()["v"])
        self.reply = (13, {"32": 60}, "confirmed")
        await self.hub.async_set_input_value(ENTITY, 32, 50)
        self.assertEqual(self.sent[-1]["cp"], {"32": 50})
        self.assertEqual(self.values()["input"]["32"], 60)
        self.assertEqual(self.values()["color_temperature"], 3002)

    async def test_terminal_away_clear_and_call_keep_the_reported_state(self):
        """Public state can reflect a newer action, including a conditional clear."""
        cases = (
            (
                8,
                1,
                {"1": POWER, "5": {"vt": 3, "ac": 3, "ev": [1, 6]}},
                {"1": 0, "5": 1},
                {"1": 1, "5": 6},
            ),
            (
                7,
                7,
                {"26": {"vt": 3, "ac": 3, "ed": 33, "ev": [0, 1, 2, 3]}},
                {"26": 2},
                {"26": 2},
            ),
            (4, 6, {"1": POWER}, {"1": 0}, {"1": 1}),
        )
        for kind, klass, caps, reported, expected in cases:
            with self.subTest(kind=kind):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(caps, {}, kind=kind, klass=klass)
                self.reply = (11, reported, "confirmed_noop")
                count = len(self.sent)
                if kind == 7:
                    await self.hub.async_set_interphone_mode(ENTITY, 2, False)
                    self.assertEqual(self.values()["input"]["26"], 2)
                elif kind == 8:
                    await self.hub.async_set_state(ENTITY, {"v": True, "m": 6})
                    self.assertEqual(self.values()["m"], 1)
                else:
                    await self.hub.async_set_state(ENTITY, {"v": True})
                    self.assertFalse(self.values()["v"])
                self.assertEqual([row["cp"] for row in self.sent[count:]], [expected])

    async def test_terminal_text_and_empty_write_only_results(self):
        """A normalized text value is observed, and an empty action supplies no state."""
        client, sent = self.use_local_client()
        await self.seed({"27": {"vt": 9, "ac": 3, "ml": 40}}, {}, kind=7)
        task = asyncio.create_task(
            self.hub.async_set_input_value(ENTITY, 27, "Requested")
        )
        frame = await asyncio.wait_for(sent.get(), 3)
        (item,) = frame["payload"]["it"]
        self.assertEqual(item["tx"], {"27": "Requested"})
        await client._async_handle_control(
            {
                "t": "platform_update",
                "contract": "PadDeviceControlResult",
                "rid": frame["rid"],
                "payload": {
                    "rsn": "confirmed",
                    "d": {
                        "ep": EPOCH,
                        "st": {
                            "ent": [
                                {
                                    "id": ENTITY,
                                    "rid": item["rid"],
                                    "rv": 11,
                                    "tx": {"27": "Reported"},
                                }
                            ]
                        },
                    },
                },
            }
        )
        await task
        self.assertEqual(self.values()["input"]["27"], "Reported")
        self.hub._device_sync.__init__(self.hub.model)
        await self.seed({"50": {"vt": 1, "ac": 2}}, {}, kind=7, klass=11)
        previous = copy.deepcopy(self.hub._device_sync.model.records["se", ENTITY].row)
        press = asyncio.create_task(self.hub.async_set_input_value(ENTITY, 50, True))
        frame = await asyncio.wait_for(sent.get(), 3)
        await self.deliver_control(client, frame, 12, {})
        await press
        self.assertEqual(
            self.hub._device_sync.model.records["se", ENTITY].row, previous
        )
        self.assertEqual(self.values().get("input", {}), {})
        self.assertTrue(sent.empty())

    async def test_terminal_invalid_values_and_unconfirmed_results(self):
        """Do not promote malformed observations, partial acceptance or failed sends."""
        for reason, reported in (
            ("confirmed", {"1": 2}),
            ("confirmed_noop", {"1": "on"}),
            ("confirmed", {"1": 1, "2": "forty"}),
            ("confirmed", {"1": True}),
            ("failed", {"1": 1, "2": 44}),
            ("sent_unconfirmed", {"1": 1, "2": 44}),
            ("response", {"1": 1, "2": 44}),
            ("unknown", {"1": 1, "2": 44}),
        ):
            with self.subTest(reason=reason, reported=reported):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed({"1": POWER, "2": PERCENT}, {"1": 0, "2": 30})
                self.reply = (11, reported, reason)
                before = len(self.sent)
                with self.assertRaises(HomeAssistantError):
                    await self.hub.async_set_state(ENTITY, {"v": True, "br": 40})
                self.assertEqual(len(self.sent), before + 1)
                if reason in ("sent_unconfirmed", "failed"):
                    self.assertEqual(self.values(), {"v": True, "br": 44})
                elif reason in ("unknown", "response"):
                    self.assertEqual(self.values(), {"v": False, "br": 30})
                else:
                    self.assertNotIn(self.values().get("br"), ("forty", 40))
                    if reported.get("1") != 1 or type(reported.get("1")) is not int:
                        self.assertFalse(self.values()["v"])

    async def test_terminal_progress_and_unrelated_frames_cannot_complete_a_request(
        self,
    ):
        """Match the actual socket's two request IDs, epoch, entity, and result kind."""
        client, sent = self.use_local_client()
        await self.seed({"1": POWER, "2": PERCENT}, {"1": 0, "2": 15})
        task = asyncio.create_task(
            self.hub.async_set_state(ENTITY, {"v": True, "br": 40})
        )
        request = await asyncio.wait_for(sent.get(), 3)
        (item,) = request["payload"]["it"]
        self.assertEqual(item["cp"], {"1": 1, "2": 40})
        for case in (
            "outer",
            "inner",
            "entity",
            "epoch",
            "revision",
            "duplicate",
            "reason",
            "unknown",
            "mixed",
        ):
            with self.subTest(case=case):
                row = {**state({"1": 1, "2": 99}, 12), "rid": item["rid"]}
                result = {
                    "t": "platform_update",
                    "contract": "PadDeviceControlResult",
                    "rid": request["rid"],
                    "payload": {
                        "rsn": "confirmed",
                        "d": {"ep": EPOCH, "st": {"ent": [row]}},
                    },
                }
                if case == "outer":
                    result["rid"] = "other"
                elif case == "inner":
                    row["rid"] = "other-item"
                elif case == "entity":
                    row["id"] = OTHER
                elif case == "epoch":
                    result["payload"]["d"]["ep"] = "prior"
                elif case == "revision":
                    row["rv"] = True
                elif case == "duplicate":
                    result["payload"]["d"]["st"]["ent"].append(row.copy())
                elif case == "reason":
                    result["payload"]["rsn"] = "response"
                elif case == "unknown":
                    result["payload"]["rsn"] = "unrecognized"
                else:
                    result["payload"]["err"] = {"code": 10}
                await client._async_handle_control(result)
                self.assertFalse(client._pending[request["rid"]].done())
                self.assertEqual(self.values(), {"v": False, "br": 15})
        await client._async_handle_control(
            {
                "t": "platform_update",
                "contract": "PadDeviceControlResult",
                "rid": request["rid"],
                "payload": {
                    "rsn": "accepted",
                    "d": {
                        "ep": EPOCH,
                        "st": {
                            "ent": [
                                {**state({"1": 1, "2": 35}, 11), "rid": item["rid"]}
                            ]
                        },
                    },
                },
            }
        )
        self.assertFalse(client._pending[request["rid"]].done())
        self.assertEqual(self.values(), {"v": True, "br": 35})
        await self.deliver_control(client, request, 12, {"1": 0, "2": 25})
        await task
        self.assertEqual(self.values(), {"v": False, "br": 25})
        self.assertTrue(sent.empty())
        self.assertFalse(client._pending)

    async def test_terminal_clear_match_keeps_the_original_condition(self):
        """Send the condition exactly once even when the next mode is different."""
        client, sent = self.use_local_client()
        await self.seed(
            {"26": {"vt": 3, "ac": 3, "ed": 33, "ev": [0, 1, 2, 3]}},
            {"26": 2},
            kind=7,
            klass=7,
        )
        task = asyncio.create_task(self.hub.async_set_interphone_mode(ENTITY, 2, False))
        frame = await asyncio.wait_for(sent.get(), 3)
        self.assertEqual(frame["contract"], "PadDeviceClearMatch")
        (item,) = frame["payload"]["it"]
        self.assertEqual(item["cp"], {"26": 2})
        await self.deliver_control(client, frame, 11, {"26": 3})
        await task
        self.assertEqual(self.values()["input"]["26"], 3)
        self.assertTrue(sent.empty())

    async def test_terminal_missing_requested_field_still_requires_fresh_revision(self):
        """An empty or partial receipt still needs evidence at least as new as issuance."""
        client, sent = self.use_local_client()
        for terminal in ("confirmed", "confirmed_noop"):
            for revision in (9, 10, 11):
                for report in ({}, {"1": 1}):
                    with self.subTest(
                        terminal=terminal, revision=revision, report=report
                    ):
                        self.hub._device_sync.__init__(self.hub.model)
                        caps = {"1": POWER, "2": PERCENT}
                        await self.seed(caps, {"1": 1, "2": 30})
                        pending = asyncio.create_task(
                            self.hub.async_set_state(ENTITY, {"br": 40})
                        )
                        frame = await asyncio.wait_for(sent.get(), 3)
                        (item,) = frame["payload"]["it"]
                        self.assertEqual(item["cp"], {"2": 40})
                        await self.send_page(
                            client,
                            "subscribe",
                            page(
                                delta=True, observations=[state({"1": 0, "2": 55}, 12)]
                            ),
                        )
                        row = {
                            "id": ENTITY,
                            "rid": item["rid"],
                            "rv": revision,
                            "ts": revision,
                        }
                        if report:
                            row["st"] = report
                        await client._async_handle_control(
                            {
                                "t": "platform_update",
                                "contract": "PadDeviceControlResult",
                                "rid": frame["rid"],
                                "payload": {
                                    "rsn": terminal,
                                    "d": {"ep": EPOCH, "st": {"ent": [row]}},
                                },
                            }
                        )
                        if revision < 10:
                            with self.assertRaises(HomeAssistantError) as caught:
                                await pending
                            self.assertEqual(
                                caught.exception.translation_key,
                                "hub_control_unconfirmed",
                            )
                        else:
                            await pending
                        self.assertEqual(self.values(), {"v": False, "br": 55})
                        self.assertTrue(sent.empty())

    async def test_terminal_write_only_revision_does_not_create_state(self):
        """Check the target revision for actions that never report a value."""
        await self.seed({"50": {"vt": 1, "ac": 2}}, {}, kind=7, klass=11)
        for revision in (9, 11):
            self.reply = (revision, {}, "confirmed")
            if revision == 9:
                with self.assertRaises(HomeAssistantError) as caught:
                    await self.hub.async_set_input_value(ENTITY, 50, True)
                self.assertEqual(
                    caught.exception.translation_key, "hub_control_unconfirmed"
                )
            else:
                await self.hub.async_set_input_value(ENTITY, 50, True)
        self.assertEqual([row["cp"] for row in self.sent], [{"50": 1}, {"50": 1}])
        self.assertEqual(self.hub.model.entities[ENTITY].state_revision, 10)
        self.assertEqual(self.values().get("input", {}), {})

    async def test_terminal_fan_rejects_conflicting_item_results(self):
        """Ignore a contradictory item until a valid terminal observation arrives."""
        client, sent = self.use_local_client()
        caps = {
            "1": POWER,
            "14": {"vt": 3, "ac": 3, "ev": [1, 4]},
            "15": {"vt": 3, "ac": 3, "ev": [1, 2, 3]},
        }
        observed = {"1": 1, "14": 4, "15": 2}
        for conflict in ({"err": {"code": 29}}, {"rsn": "failed"}):
            with self.subTest(conflict=conflict):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(caps, {"1": 0, "14": 1, "15": 1}, kind=6)
                fan = WorltyFan(self.hub, ENTITY)
                task = asyncio.create_task(fan.async_set_percentage(100))
                try:
                    request = await asyncio.wait_for(sent.get(), 3)
                    (item,) = request["payload"]["it"]
                    self.assertEqual(item["cp"], {"1": 1, "15": 3})
                    row = {**state(observed, 11), "rid": item["rid"], **conflict}
                    await client._async_handle_control(
                        {
                            "t": "platform_update",
                            "contract": "PadDeviceControlResult",
                            "rid": request["rid"],
                            "payload": {
                                "rsn": "confirmed",
                                "d": {"ep": EPOCH, "st": {"ent": [row]}},
                            },
                        }
                    )
                    self.assertEqual(self.values(), {"v": False, "vm": 1, "speed": 1})
                    self.assertFalse(client._pending[request["rid"]].done())
                    await self.deliver_control(client, request, 11, observed)
                    await task
                    self.assertEqual(self.values(), {"v": True, "vm": 4, "speed": 2})
                    self.assertEqual(fan.percentage, 66)
                    self.assertTrue(sent.empty())
                finally:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_terminal_release_and_crossed_query(self):
        """Keep a receipt through progress and retire it at the first valid end."""
        client, sent = self.use_local_client()
        await self.seed({"1": POWER}, {"1": 0})
        for revision, reason in enumerate(
            (
                "confirmed",
                "confirmed_noop",
                "failed",
                "sent_unconfirmed",
                "err",
                "error",
            ),
            11,
        ):
            with self.subTest(reason=reason):
                task = asyncio.create_task(
                    self.hub.async_set_state(ENTITY, {"v": True})
                )
                request = await asyncio.wait_for(sent.get(), 3)
                rid = request["rid"]
                await self.send_page(client, rid, page(delta=True))
                await self.deliver_control(client, request, revision, {}, "accepted")
                self.assertFalse(client._pending[rid].done())
                self.assertIn(rid, client._control_results)
                if reason == "error":
                    await client._async_handle_control(
                        {"t": "error", "request_id": rid, "code": 10}
                    )
                elif reason == "err":
                    await client._async_handle_control(
                        {
                            "t": "platform_update",
                            "rid": rid,
                            "contract": "PadDeviceControlResult",
                            "payload": {"err": {"code": 10}},
                        }
                    )
                else:
                    await self.deliver_control(
                        client, request, revision, {"1": 1}, reason
                    )
                if reason.startswith("confirmed"):
                    await task
                else:
                    with self.assertRaises(HomeAssistantError):
                        await task
                self.assertNotIn(rid, client._control_results)
                await self.deliver_control(client, request, 99, {"1": 0})
                self.assertTrue(self.values()["v"])
                self.assertTrue(sent.empty())

    async def test_late_terminal_after_cancel_or_timeout(self):
        """Malformed frames and progress cannot consume the sole late terminal."""
        client, sent = self.use_local_client()
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed({"1": POWER}, {"1": 0})
                deadline = asyncio.timeout(10)
                with patch(
                    "custom_components.worlty_core.protocol.asyncio", wraps=asyncio
                ) as clock:
                    clock.timeout.return_value = deadline
                    task = asyncio.create_task(
                        self.hub.async_set_state(ENTITY, {"v": True})
                    )
                    request = await asyncio.wait_for(sent.get(), 3)
                rid = request["rid"]
                if cancel:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    deadline.reschedule(0)
                    with self.assertRaises(HomeAssistantError) as failure:
                        await task
                    self.assertEqual(
                        failure.exception.translation_key, "hub_control_timeout"
                    )
                self.assertNotIn(rid, client._pending)
                wrong = copy.deepcopy(request)
                wrong["payload"]["it"][0]["rid"] = "unrelated"
                await self.deliver_control(client, wrong, 11, {"1": 1})
                await self.deliver_control(client, request, 11, {"1": 1}, "unknown")
                await self.deliver_control(client, request, 11, {"1": 2})
                await self.deliver_control(client, request, 9, {"1": 1})
                await self.deliver_control(client, request, 11, {}, "accepted")
                self.assertIn(rid, client._control_results)
                self.assertFalse(self.values()["v"])
                await self.deliver_control(client, request, 12, {"1": 1})
                self.assertNotIn(rid, client._control_results)
                await self.deliver_control(client, request, 13, {"1": 0})
                self.assertTrue(self.values()["v"])
                self.assertTrue(sent.empty())

    async def test_direct_write_changes_under_send_lock(self):
        """A missing or edited capability must fail even without a catalog revision."""
        client, sent = self.use_local_client()
        for edit in (
            "removed",
            "descriptor",
            "access",
            "range",
            "choices",
            "unit",
            "gas",
        ):
            with self.subTest(edit=edit):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(
                    {"1": {**POWER, "ev": [0, 1]}, "2": PERCENT},
                    {"1": 0, "2": 20},
                    kind=4 if edit == "gas" else 3,
                )
                async with client._send_lock:
                    task = asyncio.create_task(
                        self.hub.async_set_state(
                            ENTITY,
                            {"v": True} if edit == "gas" else {"v": True, "br": 40},
                        )
                    )
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
                    resource = self.hub.model.entities[ENTITY]
                    if edit == "removed":
                        resource.metadata["cp"].remove(2)
                    elif edit == "descriptor":
                        del resource.overrides["2"]
                    elif edit == "access":
                        resource.overrides["2"]["ac"] = 1
                    elif edit == "range":
                        resource.overrides["2"]["mx"] = 30
                    elif edit == "choices":
                        resource.overrides["1"]["ev"].remove(1)
                    elif edit == "unit":
                        resource.overrides["2"]["un"] = "changed"
                    else:
                        resource.metadata["name_key"] = "entity.switch.gas_valve"
                with self.assertRaises(HomeAssistantError) as failure:
                    await asyncio.wait_for(task, 2)
                self.assertEqual(
                    failure.exception.translation_key, "hub_control_changed"
                )
                self.assertTrue(sent.empty())
                self.assertFalse(client._control_results)

    async def test_heating_needs_new_action_after_temperature_change(self):
        """Reconfirmation keeps heating, but a changed target or room invalidates it."""
        caps = {
            "1": POWER,
            "3": PERCENT,
            "4": {**PERCENT, "ac": 1},
            "5": {"vt": 3, "ac": 3, "ev": [1, 6]},
            "12": {"vt": 3, "ac": 1, "ev": [0, 1, 10]},
        }
        for field, value in (("3", 17), ("4", 24)):
            with self.subTest(field=field):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed(
                    caps, {"1": 1, "3": 23, "4": 20, "5": 1, "12": 1}, kind=8, klass=1
                )
                climate = WorltyClimate(self.hub, ENTITY)
                self.reply = (11, {"1": 1, "3": 23, "4": 20}, "confirmed_noop")
                await climate.async_turn_on()
                self.assertEqual(climate.hvac_action, "heating")
                self.reply = (12, {"1": 1, field: value}, "confirmed")
                if field == "3":
                    await climate.async_set_temperature(temperature=17)
                    self.assertEqual(self.sent[-1]["cp"], {"1": 1, "3": 17})
                    self.assertEqual(climate.native_target_temperature, 17)
                else:
                    await climate.async_turn_on()
                    self.assertEqual(self.sent[-1]["cp"], {"1": 1})
                    self.assertEqual(climate.native_current_temperature, 24)
                self.assertIsNone(climate.hvac_action)
                self.reply = (13, {"1": 1}, "confirmed")
                await climate.async_turn_on()
                self.assertIsNone(climate.hvac_action)
                self.reply = (13, {"1": 1, "12": 10}, "confirmed")
                await climate.async_turn_on()
                self.assertEqual(climate.hvac_action, "idle")

    async def test_heating_action_same_revision_supplement(self):
        """An actual action at the temperature revision fills the observation gap."""
        caps = {
            "1": POWER,
            "3": PERCENT,
            "4": {**PERCENT, "ac": 1},
            "5": {"vt": 3, "ac": 3, "ev": [1, 6]},
            "12": {"vt": 3, "ac": 1},
        }
        await self.seed(
            caps, {"1": 1, "3": 23, "4": 20, "5": 1, "12": 1}, kind=8, klass=1
        )
        climate = WorltyClimate(self.hub, ENTITY)
        self.reply = (11, {"1": 1, "3": 17}, "confirmed")
        await climate.async_set_temperature(temperature=17)
        self.assertIsNone(climate.hvac_action)
        self.reply = (11, {"1": 1, "12": 10}, "confirmed_noop")
        await climate.async_turn_on()
        self.assertEqual(climate.hvac_action, "idle")

    async def test_light_scale_changes_require_a_new_observation(self):
        """Changing and reverting the level grid never reinterprets an old sample."""
        levels = {**PERCENT, "mx": 255}
        await self.seed({"1": POWER, "31": levels}, {"1": 1, "31": 64})
        light = WorltyLight(self.hub, ENTITY)
        self.assertEqual(light.brightness, 64)
        for rv, maximum in ((11, 100), (12, 255), (13, 100)):
            metadata = entity({"1": POWER, "31": {**levels, "mx": maximum}}, rv=rv)
            await self.deliver(page(metadata=[metadata], delta=True))
            self.assertIsNone(light.brightness)
            self.assertTrue(light.is_on)
        await self.deliver(
            page(observations=[state({"1": 1, "31": 64}, 14)], delta=True)
        )
        self.assertEqual(light.brightness, 163)

    async def test_light_scale_change_fences_pending_companion(self):
        """Keep a power receipt but not the scale-dependent sample from before it."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "31": {**PERCENT, "mx": 255}}
        await self.seed(caps, {"1": 0, "31": 64})
        task = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
        frame = await asyncio.wait_for(sent.get(), 3)
        for rv, maximum in ((11, 100), (12, 255)):
            meta = entity({"1": POWER, "31": {**PERCENT, "mx": maximum}}, rv=rv)
            await self.deliver(page(metadata=[meta], delta=True))
        await self.deliver_control(client, frame, 13, {"1": 1, "31": 64})
        await task
        self.assertEqual(self.values(), {"v": True})
        self.assertTrue(sent.empty())
        await self.deliver(
            page(
                metadata=[entity({"1": POWER, "31": PERCENT}, rv=14)],
                observations=[state({"1": 1, "31": 35}, 14)],
                delta=True,
            )
        )
        self.assertEqual(self.values(), {"v": True, "br_level": 35})

    async def test_heating_action_depends_on_conditions_not_arrival_order(self):
        """A late operating sample must agree with the most recent temperatures."""
        client, sent = self.use_local_client()
        caps = {
            "1": POWER,
            "3": PERCENT,
            "4": {**PERCENT, "ac": 1},
            "5": {"vt": 3, "ac": 3, "ev": [1, 6]},
            "12": {"vt": 3, "ac": 1},
        }
        for target, room in ((24, 20), (21, 20), (24, 22)):
            for order in ((11, 12), (12, 11)):
                with self.subTest(target=target, room=room, order=order):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(
                        caps,
                        {"1": 1, "3": 23, "4": 20, "5": 1, "12": 1},
                        kind=8,
                        klass=1,
                    )
                    climate = WorltyClimate(self.hub, ENTITY)
                    rows = {
                        11: {"1": 1, "3": target, "4": room, "5": 1, "12": 1},
                        12: {"1": 1, "3": 24, "4": 20},
                    }
                    calls, frames = [], {}
                    for rev in rows:
                        calls.append(
                            asyncio.create_task(
                                climate.async_set_temperature(temperature=24)
                            )
                        )
                        frames[rev] = await asyncio.wait_for(sent.get(), 3)
                        self.assertEqual(
                            frames[rev]["payload"]["it"][0]["cp"], {"1": 1, "3": 24}
                        )
                    for rev in order:
                        await self.deliver_control(client, frames[rev], rev, rows[rev])
                    await asyncio.gather(*calls)
                    self.assertEqual(climate.native_target_temperature, 24)
                    self.assertEqual(climate.native_current_temperature, 20)
                    expected = "heating" if (target, room) == (24, 20) else None
                    self.assertEqual(climate.hvac_action, expected)
                    self.assertTrue(sent.empty())

    async def test_same_light_grid_preserves_brightness(self):
        """Only real changes to the positive ordinal scale invalidate a level."""
        for choices in ({}, {"ev": [0, 2, 5, 7, 10]}):
            with self.subTest(choices=choices):
                self.hub._device_sync.__init__(self.hub.model)
                levels = {**PERCENT, "mx": 10, **choices}
                await self.seed({"1": POWER, "31": levels}, {"1": 1, "31": 5})
                light = WorltyLight(self.hub, ENTITY)
                self.assertEqual(light.brightness, 128)
                changed = {"vt": 2, "ac": 3, "mx": 10}
                if choices:
                    changed["ev"] = list(reversed(choices["ev"]))
                await self.deliver(
                    page(
                        metadata=[entity({"1": POWER, "31": changed}, rv=11)],
                        delta=True,
                    )
                )
                self.assertEqual(light.brightness, 128)
                self.assertTrue(light.is_on)

    async def test_availability_cycle_retires_only_older_requests(self):
        """Neither queued nor already-sent commands survive a parent outage."""
        client, sent = self.use_local_client()
        await self.seed({"1": POWER}, {"1": 0})
        inflight = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
        previous = await asyncio.wait_for(sent.get(), 3)
        try:
            async with client._send_lock:
                queued = asyncio.create_task(
                    self.hub.async_set_state(ENTITY, {"v": True})
                )
                await asyncio.sleep(0)
                self.assertFalse(queued.done())
                for revision, availability in ((11, 4), (12, 2)):
                    await self.deliver(status_page(availability, revision))
            with self.assertRaises(HomeAssistantError) as failure:
                await queued
            self.assertEqual(failure.exception.translation_key, "hub_control_changed")
            self.assertTrue(sent.empty())
            await self.deliver_control(client, previous, 20, {"1": 1})
            self.assertFalse(client._pending[previous["rid"]].done())
            self.assertFalse(self.values()["v"])
            new = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
            request = await asyncio.wait_for(sent.get(), 3)
            self.assertEqual(request["payload"]["it"][0]["cp"], {"1": 1})
            await self.deliver_control(client, request, 13, {"1": 1})
            await new
            self.assertTrue(self.values()["v"])
            self.assertTrue(sent.empty())
        finally:
            inflight.cancel()
            await asyncio.gather(inflight, return_exceptions=True)

    async def test_single_registration_and_retired_owner(self):
        """A stale runtime cannot unbind the replacement or change its principal."""
        from custom_components.worlty_core.coordinator import WorltyCoreCoordinator
        from custom_components.worlty_core.core_state import CoreStateError
        from custom_components.worlty_core.errors import WorltyAuthenticationError

        with patch("custom_components.worlty_core.coordinator.Store"):
            owner = WorltyCoreCoordinator(self.hass)
        self.entry.data["ha_instance_id"] = "first"
        owner.register_runtime(self.hub)
        binding = self.hub.pad_session
        owner.register_runtime(self.hub)
        self.assertIs(self.hub.pad_session, binding)
        self.entry.data["ha_instance_id"] = "changed"
        with self.assertRaises(WorltyAuthenticationError):
            owner.register_runtime(self.hub)
        other = SimpleNamespace(entry=self.entry, coordinator=None, pad_session=None)
        with self.assertRaises(CoreStateError):
            owner.register_runtime(other)
        owner.unregister_runtime(self.hub)
        owner.register_runtime(other)
        owner.unregister_runtime(self.hub)
        self.assertEqual(other.pad_session.platform_instance_id, "changed")
        with self.assertRaises(CoreStateError):
            owner.register_runtime(self.hub)
        owner.unregister_runtime(other)
        self.assertIsNone(other.coordinator)

    async def test_registration_matches_cleanup_and_shares_change(self):
        """Use real HA setup functions with the same registry keys across transitions."""
        from custom_components.worlty_core import button, select, switch, valve
        from custom_components.worlty_core.model import projected_entity_ids

        self.entry.runtime_data = self.hub
        self.entry.async_on_unload = Mock()
        registered = []
        for module in (button, switch, valve, select):
            await module.async_setup_entry(self.hass, self.entry, registered.extend)
        changes = []
        self.hub.add_model_listener(changes.append)
        for rv, kind, klass, caps in (
            (10, 7, 11, {"50": {"vt": 1, "ac": 2}}),
            (11, 7, 7, {"26": {"vt": 3, "ac": 3, "ed": 33, "ev": [0, 1, 2, 3]}}),
            (12, 4, 0, {"1": POWER}),
        ):
            changes.clear()
            meta = entity(caps, rv=rv, kind=kind, klass=klass)
            if kind == 4:
                meta["nk"] = "entity.switch.gas_valve"
            await self.deliver(
                page(
                    metadata=[meta],
                    devices=[device()] if rv == 10 else [],
                    delta=rv != 10,
                )
            )
            (change,) = (c for c in changes if c.catalog)
            self.assertIs(change.all_ids, change.all_ids)
            self.assertIn(ENTITY, change.catalog)
            resource = self.hub.model.entities[ENTITY]
            active = [r for r in registered if r._is_current_projection()]
            self.assertEqual(
                {r.unique_id: r._registration[0] for r in active},
                projected_entity_ids("hub-test", resource),
            )
            prefix = f"hub-test:{ENTITY}"
            if kind == 4:
                self.assertEqual(
                    {r.unique_id for r in active}, {prefix, prefix + ":cp:1"}
                )
            elif klass == 11:
                self.assertEqual(
                    {r.unique_id for r in active},
                    {prefix + ":cp:50", prefix + ":cp:50:action"},
                )
            else:
                self.assertTrue(
                    {prefix + f":cp:26:mode:{v}" for v in (1, 2, 3)}.issubset(
                        {r.unique_id for r in active}
                    )
                )
            count = len(registered)
            await self.deliver(page(observations=[state({}, rv)], delta=True))
            self.assertEqual(len(registered), count)
            self.assertFalse(changes[-1].catalog)
            self.assertIs(resource.metadata, self.hub.model.entities[ENTITY].metadata)

    async def test_receiver_shares_only_frozen_generations(self):
        """A rename keeps write authority. A permission cycle creates a new one."""
        await self.seed({"1": POWER, "2": PERCENT}, {"1": 1, "2": 40})
        original = self.hub.model.entities[ENTITY]
        await self.deliver(
            page(observations=[state({"1": 0, "2": 10}, 11)], delta=True)
        )
        self.assertEqual(original.observation.row["st"]["2"], 40)
        self.assertEqual(original.observation.versions["2"], 10)
        for version, access in ((11, 3), (12, 1), (13, 3)):
            meta = entity({"1": POWER, "2": {**PERCENT, "ac": access}}, rv=version)
            meta["nm"] = str(version)
            await self.deliver(page(metadata=[meta], delta=True))
            current = self.hub.model.entities[ENTITY]
            self.assertIs(original.writes["1"], current.writes["1"])
            if version == 11:
                self.assertIs(original.writes["2"], current.writes["2"])
        self.assertIsNot(original.writes["2"], current.writes["2"])
        self.assertIs(
            current.observation.row,
            self.hub._device_sync.model.records["se", ENTITY].row,
        )
        self.assertIs(
            current.observation.versions,
            self.hub._device_sync.model.records["se", ENTITY].versions,
        )

    async def test_lost_link_grace_does_not_grant_control(self):
        """Keep values for 60 seconds, never replay a write after reconnection."""
        await self.seed({"1": POWER, "2": PERCENT}, {"1": 1, "2": 40})
        light = WorltyLight(self.hub, ENTITY)
        loop = self.hass.loop
        now = loop.time()
        self.hub._set_connected(False)
        timer = self.hub._grace_timer
        self.assertTrue(60 <= timer.when() - now < 61)
        self.assertTrue(light.available)
        self.assertEqual(light.brightness, 102)
        with self.assertRaises(HomeAssistantError):
            await light.async_turn_off()
        self.hub._set_connected(False)
        self.assertIs(self.hub._grace_timer, timer)
        timer.cancel()
        self.hub._grace_expired()
        self.assertFalse(light.available)
        await self.deliver(
            page(observations=[state({"1": 1, "2": 60}, 11)], delta=True)
        )
        self.assertTrue(light.available)
        self.assertEqual(light.brightness, 153)
        self.assertFalse(self.sent)

    async def test_stale_timer_and_direct_origin_edit(self):
        """Ignore a retired deadline and reject a device edit made under the send lock."""
        client, sent = self.use_local_client()
        await self.seed({"1": POWER}, {"1": 0})
        self.hub._arm_device_transfer_timeout()
        first = self.hub._device_transfer_timeout._callback
        self.assertIsNotNone(first)
        self.hub._cancel_device_transfer_timeout()
        self.hub._arm_device_transfer_timeout()
        first()
        self.assertTrue(self.hub.connected)
        self.assertIsNone(self.hub._device_resync_task)
        self.hub._cancel_device_transfer_timeout()
        async with client._send_lock:
            queued = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
            await asyncio.sleep(0)
            self.assertFalse(queued.done())
            self.hub.model.devices[DEVICE]["source"]["native_key"] = "Yg"
        with self.assertRaises(HomeAssistantError):
            await asyncio.wait_for(queued, 2)
        self.assertTrue(sent.empty())
        self.assertFalse(client._pending)

    async def test_metadata_rename_keeps_registration_and_slider(self):
        """Keep existing IDs and the level grid through state-only traffic."""
        caps = {"1": POWER, "31": {**PERCENT, "mx": 255}}
        await self.seed(caps, {"1": 1, "31": 50})
        resource = self.hub.model.entities[ENTITY]
        light = WorltyLight(self.hub, ENTITY)
        changes = []
        self.hub.add_model_listener(changes.append)
        await self.deliver(
            page(observations=[state({"1": 1, "31": 77}, 11)], delta=True)
        )
        self.assertEqual(light.brightness, 77)
        self.assertIs(light.resource.levels, resource.levels)
        meta = {**entity(caps, rv=12), "nm": "Living room"}
        await self.deliver(page(metadata=[meta], delta=True))
        self.assertFalse(changes[-1].catalog)
        self.assertIn(ENTITY, changes[-1].all_ids)
        self.assertEqual(light.brightness, 77)
        self.assertEqual(light.unique_id, f"hub-test:{ENTITY}")

    async def test_recreated_target_keeps_removed_state_floor(self):
        """Metadata and state have independent revisions, including after deletion."""
        caps = {"1": POWER, "2": PERCENT}
        for rv in (9, 10, 11, 13):
            for reason in ("confirmed", "confirmed_noop"):
                with self.subTest(rv=rv, reason=reason):
                    self.hub._device_sync.__init__(self.hub.model)
                    await self.seed(caps, {"1": 0, "2": 45})
                    gone = page(delta=True)
                    gone["rm"] = {"me": [{"id": ENTITY, "rv": 11}]}
                    gone["rev"]["me"] = 11
                    gone["sc"]["me"] = gone["pc"]["me"] = gone["cnt"] = gone["tc"] = 1
                    await self.deliver(gone)
                    await self.deliver(page(metadata=[entity(caps, rv=12)], delta=True))
                    self.assertEqual(self.values(), {})
                    start = len(self.sent)
                    self.reply = (rv, {"1": 1}, reason)
                    if rv <= 10:
                        with self.assertRaises(HomeAssistantError) as failure:
                            await self.hub.async_set_state(ENTITY, {"v": True})
                        self.assertEqual(
                            failure.exception.translation_key, "hub_control_unconfirmed"
                        )
                        self.assertEqual(self.values(), {})
                    else:
                        await self.hub.async_set_state(ENTITY, {"v": True})
                        self.assertEqual(self.values(), {"v": True})
                    self.assertEqual(
                        [item["cp"] for item in self.sent[start:]], [{"1": 1}]
                    )

    async def test_initial_recovery_keeps_loop_until_reconnect_or_reauth(self):
        """Retiring a broken initial query must never cancel its connection owner."""
        from custom_components.worlty_core.const import CONF_TLS_SPKI_SHA256

        for code in (27, 6, None):
            with self.subTest(code=code):
                client, sent = self.use_local_client()
                hub = self.hub
                hub.connected = False
                hub._stop.clear()
                hub.entry.data[CONF_TLS_SPKI_SHA256] = "a" * 64
                hub.entry.async_start_reauth = Mock()

                async def close():
                    pass

                async def connect(client=client, sent=sent, close=close):
                    client._websocket = SimpleNamespace(
                        closed=False, send_json=sent.put, close=close
                    )
                    client._verified_spki_sha256 = "a" * 64
                    client.granted_scope_mask = 3
                    client.granted_scopes = ("observe", "control")
                    client._reader_task = asyncio.create_task(asyncio.Event().wait())

                async def error(rid, status, client=client):
                    await client._async_handle_control(
                        {
                            "t": "error",
                            "request_id": rid,
                            "code": status,
                            "retryable": status == 27,
                        }
                    )

                client.async_connect = connect
                client._websocket = None
                owner = hub._connection_task = asyncio.create_task(
                    hub._async_connection_loop()
                )
                try:
                    request = await asyncio.wait_for(sent.get(), 3)
                    await error(request["rid"], 8)
                    query = await asyncio.wait_for(sent.get(), 3)
                    self.assertEqual(query["contract"], "PadDeviceSyncQuery")
                    if code is None:
                        owner.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await owner
                        hub.entry.async_start_reauth.assert_not_called()
                        continue
                    await error(request["rid"], code)
                    await error(query["rid"], 8)
                    if code == 6:
                        await asyncio.wait_for(asyncio.shield(owner), 3)
                        hub.entry.async_start_reauth.assert_called_once_with(hub.hass)
                    else:
                        new = await asyncio.wait_for(sent.get(), 4)
                        self.assertEqual(new["t"], "subscribe")
                        self.assertNotEqual(new["rid"], request["rid"])
                        await self.send_page(
                            client,
                            new["rid"],
                            page(
                                metadata=[entity({"1": POWER, "2": PERCENT})],
                                devices=[device()],
                                observations=[state({"1": 1, "2": 65}, 12)],
                            ),
                        )
                        self.assertTrue(hub.connected)
                        self.assertEqual(self.values()["br"], 65)
                        hub.entry.async_start_reauth.assert_not_called()
                    self.assertFalse(owner.cancelled())
                    self.assertTrue(sent.empty())
                finally:
                    await hub.async_stop()
                    self.assertFalse(client._pending)
                    self.assertFalse(hub.connected)

    async def test_group_source_check_once_per_parent(self):
        """A metadata burst or full baseline verifies an entire parent once."""
        caps = {"1": POWER}
        members = (ENTITY, OTHER)
        with patch.object(
            self.hub, "_control_source", wraps=self.hub._control_source
        ) as source:
            await self.deliver(
                page(
                    metadata=[entity(caps, ident=i) for i in members],
                    devices=[device(members=members)],
                )
            )
            self.assertEqual(source.call_count, 1)
            source.reset_mock()
            await self.deliver(
                page(devices=[device(members=members, rv=11)], delta=True)
            )
            self.assertEqual(source.call_count, 1)
            self.assertEqual(set(self.hub._control_sources), set(members))

    async def test_live_subscription_recovers_after_query_rejection(self):
        """A fresh subscription baseline can beat a scheduled reconnect."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 10})
        rid, task = await self.start_recovery(client, sent)
        await client._async_handle_control({"t": "error", "request_id": rid, "code": 8})
        await asyncio.wait_for(task, 3)
        self.assertTrue(self.hub._device_reconnect.is_set())
        for owner, revision, brightness in ((rid, 33, 99), ("subscribe", 13, 65)):
            await self.send_page(
                client,
                owner,
                page(
                    metadata=[entity(caps, rv=revision)],
                    devices=[device(rv=revision)],
                    observations=[state({"1": 1, "2": brightness}, revision)],
                ),
            )
            recovered = owner == "subscribe"
            self.assertEqual(self.hub.connected, recovered)
            self.assertEqual(self.hub._device_reconnect.is_set(), not recovered)
            self.assertEqual(self.values()["br"], 65 if recovered else 10)
        self.assertTrue(sent.empty())

    async def test_name_only_update_keeps_writes_and_skips_entrance_work(self):
        """Retain the live registration and device definition for a label change."""
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 35})
        before = self.hub.model.entities[ENTITY]
        from custom_components.worlty_core import device_sync

        with (
            patch.object(
                device_sync,
                "_entrances",
                wraps=device_sync._entrances,
            ) as entrances,
        ):
            await self.deliver(
                page(metadata=[{**entity(caps, rv=11), "nm": "Office"}], delta=True)
            )
            entrances.assert_not_called()
        current = self.hub.model.entities[ENTITY]
        self.assertEqual(current.metadata["name"], "Office")
        self.assertIs(current.writes, before.writes)
        self.assertIs(current.observation.row, before.observation.row)
        self.assertEqual(current.state, {"v": True, "br": 35})

    async def test_sync_buffer_owns_pages_before_query_dispatch(self):
        """Reserve the query before launching it and replay an independent sample."""
        client, sent = self.use_local_client()
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 10})
        self.hub._recover_device_transfer()
        rid = self.hub._device_query_rid
        self.assertTrue(rid)
        self.assertTrue(sent.empty())
        pending = page(observations=[state({"1": 1, "2": 65}, 13)], delta=True)
        await self.send_page(client, "subscribe", pending)
        pending["st"]["ent"][0]["st"]["2"] = 99
        query = await asyncio.wait_for(sent.get(), 3)
        self.assertEqual(query["rid"], rid)
        await self.send_page(
            client,
            rid,
            page(
                metadata=[entity(caps)],
                devices=[device()],
                observations=[state({"1": 1, "2": 35}, 12)],
            ),
        )
        await self.hub._device_resync_task
        self.assertTrue(self.hub.connected)
        self.assertEqual(self.values()["br"], 65)
        self.assertTrue(sent.empty())

    async def test_sync_duplicate_removal_and_late_budget_error_are_atomic(self):
        """Reject a repeated ID and retained byte overflow before committing any edits."""
        from custom_components.worlty_core import device_sync

        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 10})
        receiver = self.hub._device_sync
        original = self.hub.model.entities[ENTITY]
        old = copy.deepcopy((receiver.model.records, receiver._retained_bytes))
        mixed = page(observations=[state({"1": 0}, 12)], delta=True)
        mixed["rm"] = {"se": [{"id": ENTITY, "rv": 12}]}
        mixed["pc"]["se"] = mixed["sc"]["se"] = mixed["cnt"] = mixed["tc"] = 2
        with self.assertRaisesRegex(ValueError, "incomplete") as duplicate:
            receiver.accept(mixed)
        self.assertIn("repeated", str(duplicate.exception.__cause__))
        with patch.object(device_sync, "_MAX_BUFFER_BYTES", receiver._retained_bytes):
            larger = page(observations=[state({"1": 1, "2": 100}, 11)], delta=True)
            with self.assertRaises(ValueError) as failure:
                receiver.accept(larger)
            self.assertIn("memory capacity", str(failure.exception.__cause__))
        self.assertEqual(old, (receiver.model.records, receiver._retained_bytes))
        self.assertIs(self.hub.model.entities[ENTITY], original)
        receiver.accept(page(observations=[state({"1": 0}, 14)], delta=True))
        self.assertEqual(self.values(), {"v": False})

    async def test_parentless_receipt_survives_progress_and_subscription(self):
        """A device with no parent must not look like a detached device."""
        for kind in ("progress", "subscription"):
            for parent in (None, ""):
                with self.subTest(kind=kind, parent=parent):
                    self.hub._device_sync.__init__(self.hub.model)
                    client, sent = self.use_local_client()
                    meta = entity({"1": POWER, "2": PERCENT}, parent="")
                    if parent is None:
                        del meta["did"]
                    await self.deliver(
                        page(metadata=[meta], observations=[state({"1": 0, "2": 40})])
                    )
                    task = asyncio.create_task(
                        self.hub.async_set_state(ENTITY, {"v": True})
                    )
                    frame = await asyncio.wait_for(sent.get(), 3)
                    self.assertEqual(frame["payload"]["it"][0]["cp"], {"1": 1})
                    if kind == "progress":
                        await self.deliver_control(
                            client, frame, 11, {"2": 60}, "accepted"
                        )
                    else:
                        await self.deliver(
                            page(
                                observations=[state({"1": 0, "2": 60}, 11)], delta=True
                            )
                        )
                    self.assertFalse(client._pending[frame["rid"]].done())
                    await self.deliver_control(client, frame, 12, {"1": 1})
                    try:
                        self.assertTrue(client._pending[frame["rid"]].done())
                        await task
                    finally:
                        if not task.done():
                            task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    self.assertEqual(self.values(), {"v": True, "br": 60})
                    self.assertTrue(sent.empty())

    async def test_only_canonical_capabilities_choose_a_single_value(self):
        """An unrecognized key is retained as raw data without claiming the HA value."""
        for kind in (1, 2, 7):
            for key in ("custom", "003", "1234567890"):
                for mixed in (False, True):
                    with self.subTest(kind=kind, extension=key, mixed=mixed):
                        self.hub._device_sync.__init__(self.hub.model)
                        raw = {key: 98}
                        if mixed:
                            raw["4"] = 24
                        await self.seed(
                            dict.fromkeys(raw, {"vt": 2, "ac": 1}), raw, kind=kind
                        )
                        self.assertEqual(self.values().get("v"), 24 if mixed else None)
                        self.assertEqual(
                            self.hub.model.entities[ENTITY].observation.row["st"], raw
                        )

    async def test_parent_availability_and_control_use_identical_types(self):
        """Only literal True enables a parent and only integer 4 is unavailable."""
        for field, value in (("en", 1), ("en", "true"), ("av", 4.0), ("av", 4)):
            for queued in (True, False):
                with self.subTest(field=field, value=value, queued=queued):
                    self.hub._device_sync.__init__(self.hub.model)
                    client, sent = self.use_local_client()
                    await self.seed({"1": POWER}, {"1": 0})
                    allowed = field == "av" and type(value) is float
                    if queued:
                        await client._send_lock.acquire()
                    task = asyncio.create_task(
                        self.hub.async_set_state(ENTITY, {"v": True})
                    )
                    try:
                        await asyncio.sleep(0)
                        if not queued:
                            frame = await asyncio.wait_for(sent.get(), 3)
                        for rev, v in ((11, value), (12, True if field == "en" else 2)):
                            if field == "en":
                                delta = page(
                                    delta=True, devices=[{**device(rv=rev), "en": v}]
                                )
                            else:
                                delta = status_page(v, rev)
                            await self.deliver(delta)
                            self.assertEqual(
                                self.hub.model.resource_available(
                                    self.hub.model.entities[ENTITY]
                                ),
                                allowed or rev == 12,
                            )
                        if queued:
                            client._send_lock.release()
                            await asyncio.sleep(0)
                            if not allowed:
                                self.assertTrue(sent.empty())
                                with self.assertRaises(HomeAssistantError):
                                    await task
                                continue
                            frame = await asyncio.wait_for(sent.get(), 3)
                        await self.deliver_control(client, frame, 13, {"1": 1})
                        self.assertEqual(client._pending[frame["rid"]].done(), allowed)
                        if allowed:
                            await task
                        self.assertIs(self.values()["v"], allowed)
                    finally:
                        if client._send_lock.locked():
                            client._send_lock.release()
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_parent_move_waits_for_verified_identity(self):
        """Late and simultaneous parent metadata must agree for a retained resource."""
        caps = {"1": POWER, "2": PERCENT}
        for native in ("YQ", "Yg"):
            for late, between in ((False, False), (True, False), (True, True)):
                with self.subTest(native=native, late=late, between=between):
                    self.hub._device_sync.__init__(self.hub.model)
                    self.hub._control_sources.clear()
                    await self.seed(caps, {"1": 1, "2": 70})
                    target = device(SECOND, rv=13, native=native)
                    await self.deliver(
                        page(
                            metadata=[entity(caps, parent=SECOND, rv=11)],
                            devices=[] if late else [target],
                            delta=True,
                        )
                    )
                    light = WorltyLight(self.hub, ENTITY)
                    if late:
                        self.assertFalse(light.available)
                        with self.assertRaises(HomeAssistantError):
                            await light.async_turn_off()
                        if between:
                            await self.deliver(
                                page(
                                    observations=[state({"1": 1, "2": 55}, 12)],
                                    delta=True,
                                )
                            )
                        await self.deliver(page(devices=[target], delta=True))
                    self.assertTrue(light.available)
                    self.assertEqual(light.resource.device_id, SECOND)
                    self.assertEqual(
                        self.values(),
                        {"v": True, "br": 55 if between else 70}
                        if native == "YQ"
                        else {},
                    )
                    self.assertEqual(
                        self.hub._control_source_available(light.resource),
                        native == "YQ",
                    )
                    self.assertFalse(self.sent)

    async def test_hub_400_single_parent_does_not_visit_all_children(self):
        """Check sparse work directly, without depending on timing or storage layout."""
        from custom_components.worlty_core.model import WorltyResource

        ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(400)]
        parents = [f"10000000-0000-4000-8000-{i:012d}" for i in range(400)]
        caps = {"1": POWER, "2": PERCENT}
        baseline = page(
            metadata=[
                entity(caps, ident=i, parent=p)
                for i, p in zip(ids, parents, strict=True)
            ],
            devices=[device(p) for p in parents],
            observations=[state({"1": 1, "2": 40}, 10, i) for i in ids],
        )
        rx = self.hub._device_sync
        rx.accept(baseline)
        before = self.hub.model.entities.copy()
        inspected = set()
        getter = WorltyResource.device_id.fget

        def count_parent(r):
            inspected.add(r.entity_id)
            return getter(r)

        with patch.object(WorltyResource, "device_id", property(count_parent)):
            self.assertFalse(rx.accept(baseline).all_ids)
            self.assertFalse(inspected)
            for delta in (
                page(
                    devices=[{**device(parents[0], rv=11), "nm": "Kitchen"}], delta=True
                ),
                page(observations=[state({"1": 1, "2": 55}, 12, ids[0])], delta=True),
            ):
                self.assertEqual(rx.accept(delta).all_ids, {ids[0]})
                self.assertFalse(inspected - {ids[0]})
        self.assertEqual(self.values(ids[0])["br"], 55)
        self.assertTrue(all(before[i] is self.hub.model.entities[i] for i in ids[1:]))

    async def test_hide_and_rename_do_not_relink_a_child(self):
        """A registration change need not change the parent index."""
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 35})
        model = self.hub.model
        siblings = model.children[DEVICE]
        previous = model.entities[ENTITY].observation
        changes = []
        self.hub.add_model_listener(changes.append)
        for rv, visible in ((11, 0), (12, 1), (13, 1)):
            row = dict(entity(caps, rv=rv), vis=visible, nm=f"Label {rv}")
            await self.deliver(page(metadata=[row], delta=True))
            self.assertEqual(ENTITY in changes[-1].catalog, rv != 13)
            self.assertIs(model.children[DEVICE], siblings)
            self.assertIs(model.entities[ENTITY].observation, previous)
        await self.deliver(
            page(metadata=[entity(caps, rv=14, parent=SECOND)], delta=True)
        )
        self.assertNotIn(DEVICE, model.children)
        self.assertEqual(model.children[SECOND], {ENTITY})
        self.assertFalse(self.hub.model.resource_available(model.entities[ENTITY]))

    async def test_rejected_parent_transfer_preserves_membership_and_control(self):
        """A valid move and an outage must commit together or leave no trace."""
        caps = {"1": POWER}
        await self.seed(caps, {"1": 1})
        rx = self.hub._device_sync
        move = page(
            metadata=[entity(caps, rv=11, parent=SECOND)],
            devices=[device(SECOND, rv=11)],
            statuses=[{"id": SECOND, "rv": 11, "av": 4}],
            delta=True,
        )
        original = rx.model.entities[ENTITY]
        with (
            patch("custom_components.worlty_core.device_sync._MAX_RECORDS", 4),
            self.assertRaises(ValueError) as failure,
        ):
            rx.accept(move)
        self.assertIn("memory capacity", str(failure.exception.__cause__))
        self.assertEqual(rx.model.children, {DEVICE: {ENTITY}})
        self.assertIs(rx.model.entities[ENTITY], original)
        self.assertNotIn(SECOND, rx.model.devices)
        self.assertTrue(rx.model.resource_available(original))
        rx.accept(move)
        self.assertEqual(rx.model.children, {SECOND: {ENTITY}})
        self.assertFalse(rx.model.resource_available(rx.model.entities[ENTITY]))

    async def test_epoch_reuses_registration_but_not_authority_or_state(self):
        """Rebuild the index and invalidate in-flight writes without re-adding a light."""
        caps = {"1": POWER, "2": PERCENT}
        await self.seed(caps, {"1": 1, "2": 35})
        model = self.hub.model
        previous = model.entities[ENTITY]
        changes = []
        self.hub.add_model_listener(changes.append)
        fresh = page(
            metadata=[entity(caps)],
            devices=[device()],
            observations=[state({"1": 0}, 1)],
        )
        await self.deliver(dict(fresh, ep="replacement"))
        self.assertFalse(any(c.catalog for c in changes))
        self.assertEqual(model.children, {DEVICE: {ENTITY}})
        self.assertIsNot(
            previous.control_identity, model.entities[ENTITY].control_identity
        )
        self.assertEqual(self.values(), {"v": False})
        self.assertEqual(previous.state, {"v": True, "br": 35})
        await self.deliver(dict(page(), ep="empty"))
        self.assertTrue(any(ENTITY in c.catalog for c in changes))
        self.assertFalse(model.children)
        self.assertFalse(model.entities)

    async def test_status_removal_and_replay_use_the_same_revision(self):
        """A removed offline status must not reappear through a delayed frame."""
        await self.seed({"1": POWER}, {"1": 1})
        light = WorltyLight(self.hub, ENTITY)
        await self.deliver(status_page(4, 11))
        self.assertFalse(light.available)
        removed = status_page(4, 12)
        removed["rm"] = {"sd": [{"id": DEVICE, "rv": 12}]}
        removed["st"]["dev"].clear()
        await self.deliver(removed)
        for rv in (11, 12):
            await self.deliver(status_page(4, rv))
            self.assertTrue(light.available)
        await self.deliver(status_page(4, 13))
        self.assertFalse(light.available)

    async def test_entrance_views_have_only_local_effects(self):
        """Resolve one valid anchor, suppress ambiguity and ignore unrelated views."""
        from custom_components.worlty_core import device_sync

        mode = {"26": {"vt": 3, "ac": 3, "ed": 33, "ev": [0, 1, 2]}}
        home = {
            **entity(mode, kind=7, klass=7),
            "nk": "entity.setting.interphone.home.mode",
        }
        common = {
            **entity(mode, kind=7, klass=7, ident=OTHER),
            "nk": "entity.setting.interphone.apartment.mode",
        }
        timer = {
            **entity({"10": PERCENT}, kind=7, ident=GROUP),
            "nk": "entity.setting.interphone.open_wait",
            "nm": "My timer",
        }

        def frame(label, anchor, rv, *, members=True):
            graph = page(delta=True)
            graph["md"]["vw"] = [
                {
                    "id": anchor,
                    "rv": rv,
                    "nk": "view.interphone." + label,
                    "dsp": {"sec": {"cp": 26, "eid": anchor}},
                    "mb": [{"eid": anchor}, {"eid": GROUP}]
                    if members
                    else [{"eid": anchor}],
                }
            ]
            graph["pc"]["mv"] = graph["sc"]["mv"] = graph["cnt"] = graph["tc"] = 1
            graph["rev"]["mv"] = rv
            return graph

        def entrance():
            metadata = self.hub.model.entities[GROUP].metadata
            self.assertEqual(metadata["name"], "My timer")
            return metadata.get("interphone_entrance")

        await self.deliver(page(metadata=[home, common, timer], devices=[device()]))
        await self.deliver(frame("home", ENTITY, 11))
        self.assertEqual(entrance(), "home")
        with patch.object(
            device_sync, "_entrances", wraps=device_sync._entrances
        ) as resolve:
            await self.deliver(frame("other", SECOND, 12))
            await self.deliver(
                page(devices=[{**device(rv=13), "nm": "Updated"}], delta=True)
            )
            resolve.assert_not_called()
        await self.deliver(frame("apartment", OTHER, 14))
        self.assertIsNone(entrance())
        await self.deliver(frame("home", ENTITY, 15, members=False))
        self.assertEqual(entrance(), "apartment")
        await self.deliver(
            page(metadata=[{**timer, "rv": 16, "did": SECOND}], delta=True)
        )
        self.assertIsNone(entrance())

    async def test_one_receipt_one_validation_and_partial_merge(self):
        """Keep the newer ON and a late companion without validating a row twice."""
        client, sent = self.use_local_client()
        await self.seed({"1": POWER, "2": PERCENT}, {"1": 0, "2": 20})
        rx = self.hub._device_sync
        with patch.object(
            rx, "valid_control_row", wraps=rx.valid_control_row
        ) as checked:
            older = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": False}))
            first = await asyncio.wait_for(sent.get(), 3)
            newer = asyncio.create_task(self.hub.async_set_state(ENTITY, {"v": True}))
            second = await asyncio.wait_for(sent.get(), 3)
            await self.deliver_control(client, second, 12, {"1": 1})
            await newer
            self.assertEqual(checked.call_count, 1)
            await self.deliver_control(client, first, 11, {"1": 0, "2": 55})
            await older
            self.assertEqual(checked.call_count, 2)
            self.assertEqual(self.values(), {"v": True, "br": 55})
            self.assertTrue(sent.empty())

    async def test_conflicting_parent_and_new_grid_commit_together(self):
        """A same-cut identity conflict suppresses the sample, not the whole transfer."""
        for split in (True, False):
            with self.subTest(split=split):
                self.hub._device_sync.__init__(self.hub.model)
                self.hub._control_sources.clear()
                caps = {"1": POWER, "31": {**PERCENT, "mx": 255}}
                values = {"1": 1, "31": 45}
                await self.seed(caps, values)
                caps["31"] = {**PERCENT}
                delta = page(
                    metadata=[entity(caps, rv=11)],
                    devices=[device(native="Yg")],
                    observations=[state(values, 11)],
                    delta=True,
                )
                light = WorltyLight(self.hub, ENTITY)
                if split:
                    first, delta = self.split_page(delta)
                    self.assertFalse(await self.deliver(first))
                    self.assertTrue(light.available)
                    self.assertEqual(light.brightness, 45)
                self.assertTrue(await self.deliver(delta))
                self.assertFalse(light.available)
                self.assertEqual(self.values(), {})
                self.assertIsNone(light.brightness)
                with self.assertRaises(HomeAssistantError):
                    await light.async_turn_on()
                self.assertFalse(self.sent)
                await self.deliver(
                    page(
                        metadata=[entity(caps, rv=12)],
                        devices=[device(rv=12)],
                        observations=[state(values, 12)],
                    )
                )
                self.assertTrue(light.available)
                self.assertEqual(self.values(), {"v": True, "br_level": 45})
                self.assertEqual(light.brightness, round(45 * 255 / 100))

    async def test_binary_sensor_uses_status_with_metadata(self):
        """Time and diagnostic codes must never determine binary state."""
        from custom_components.worlty_core.binary_sensor import WorltyBinarySensor

        for cls, key in ((16, "21"), (0, "21"), (7, "11")):
            with self.subTest(cls=cls):
                self.hub._device_sync.__init__(self.hub.model)
                extra = {"24": 1780000000123}
                caps = {key: {"vt": 1, "ac": 1}, "24": {"vt": 6, "ac": 1}}
                if cls == 7:
                    caps["20"] = {"vt": 2, "ac": 1}
                    extra["20"] = 37
                await self.seed(caps, {key: 0, **extra}, kind=1, klass=cls)
                sensor = WorltyBinarySensor(self.hub, ENTITY)
                identity = sensor.unique_id
                self.assertIs(sensor.is_on, False)
                for rv, value in enumerate(
                    [1, 0, True, False, 2, -1, "1", 1.0, None], 11
                ):
                    values = extra if value is None else {**extra, key: value}
                    await self.deliver(
                        page(observations=[state(values, rv)], delta=True)
                    )
                    expected = (
                        bool(value)
                        if type(value) in (bool, int) and value in (0, 1)
                        else None
                    )
                    self.assertIs(sensor.is_on, expected)
                    self.assertEqual(sensor.unique_id, identity)
                    self.assertEqual(
                        sensor.extra_state_attributes["worlty_timestamp_ms"],
                        extra["24"],
                    )
                    if cls == 7:
                        self.assertEqual(
                            sensor.extra_state_attributes["worlty_fault_code"], 37
                        )
                self.assertFalse(self.sent)

    async def test_binary_sensor_primary_missing_or_revoked(self):
        """Do not fall back to another field after loss of read permission."""
        from custom_components.worlty_core.binary_sensor import WorltyBinarySensor

        for cls, key in ((16, "21"), (7, "11")):
            with self.subTest(cls=cls):
                self.hub._device_sync.__init__(self.hub.model)
                primary = {"vt": 1, "ac": 1}
                extra = {"24": {"vt": 6, "ac": 1}}
                values = {key: 1, "24": 1780000000123}
                await self.seed({key: primary, **extra}, values, kind=1, klass=cls)
                sensor = WorltyBinarySensor(self.hub, ENTITY)
                self.assertTrue(sensor.is_on)
                for rv, field in enumerate(
                    ({"vt": 1, "ac": 2}, {"vt": 2, "ac": 1}, None), 11
                ):
                    caps = {**extra, key: field} if field else extra
                    await self.deliver(
                        page(
                            metadata=[entity(caps, rv=rv, kind=1, klass=cls)],
                            observations=[state(values, rv)],
                            delta=True,
                        )
                    )
                    self.assertIsNone(sensor.is_on)
                await self.deliver(
                    page(
                        metadata=[
                            entity({key: primary, **extra}, rv=14, kind=1, klass=cls)
                        ],
                        observations=[state({key: 0}, 14)],
                        delta=True,
                    )
                )
                self.assertIs(sensor.is_on, False)
                self.assertNotIn("worlty_timestamp_ms", sensor.extra_state_attributes)

    async def test_binary_sensor_legacy_and_auxiliary_only(self):
        """Keep one-field boolean and numeric sensors and their registry identities."""
        from custom_components.worlty_core.binary_sensor import WorltyBinarySensor

        for cap, vt, val, expected in (
            ("21", 1, 0, False),
            ("21", 1, 1, True),
            ("1", 1, 1, True),
            ("4", 2, 24, True),
            ("24", 6, 1780000000123, None),
            ("20", 2, 7, None),
        ):
            with self.subTest(cap=cap, val=val):
                self.hub._device_sync.__init__(self.hub.model)
                await self.seed({cap: {"vt": vt, "ac": 1}}, {cap: val}, kind=1)
                sensor = WorltyBinarySensor(self.hub, ENTITY)
                self.assertIs(sensor.is_on, expected)
                self.assertEqual(sensor.unique_id, f"hub-test:{ENTITY}")

    async def test_hub_name_primary_and_secondary_defaults(self):
        """The device supplies the primary name, while attributes have short labels."""
        from custom_components.worlty_core.binary_sensor import WorltyBinarySensor
        from custom_components.worlty_core.switch import WorltySwitch
        from custom_components.worlty_core.valve import WorltyGasValve

        cases = (
            (
                "device.air_conditioner",
                "거실 에어컨",
                8,
                2,
                "entity.climate.air_conditioner",
                "에어컨 3",
                WorltyClimate,
                None,
            ),
            (
                "device.air_conditioner",
                "거실 에어컨",
                1,
                7,
                "entity.binary.air_conditioner.device_fault",
                "에어컨 3 장치 오류",
                WorltyBinarySensor,
                "오류",
            ),
            (
                "device.binary.motion",
                "현관 앞 동작 감지",
                1,
                16,
                "entity.binary.motion",
                "동작 감지 0",
                WorltyBinarySensor,
                None,
            ),
            (
                "device.gas.valve",
                "주방 가스밸브",
                4,
                0,
                "entity.switch.gas_valve",
                "가스밸브 0",
                WorltyGasValve,
                None,
            ),
            (
                "device.light.all_off",
                "현관 일괄소등",
                4,
                8,
                "entity.switch.all_off",
                "일괄소등",
                WorltySwitch,
                None,
            ),
            (
                "device.elevator",
                "월패드 엘리베이터",
                4,
                6,
                "entity.switch.elevator_call",
                "엘리베이터 호출",
                WorltySwitch,
                "호출",
            ),
            (
                "device.elevator",
                "월패드 엘리베이터",
                1,
                0,
                "entity.binary.elevator_arrival",
                "엘리베이터 도착",
                WorltyBinarySensor,
                "도착",
            ),
            (
                "device.interphone",
                "인터폰",
                1,
                33,
                "entity.interphone.home.call_state",
                "세대현관 호출 상태",
                WorltyBinarySensor,
                "세대현관 호출",
            ),
            (
                "device.interphone",
                "인터폰",
                1,
                33,
                "entity.interphone.apartment.call_state",
                "공동현관 호출 상태",
                WorltyBinarySensor,
                "공동현관 호출",
            ),
        )
        self.hass.config.language = "ko"
        for device_key, parent, tp, cls, key, label, factory, expected in cases:
            with self.subTest(key=key):
                self.hub._device_sync.__init__(self.hub.model)
                meta = {
                    **entity({"1": POWER}, kind=tp, klass=cls),
                    "nk": key,
                    "dn": {"ko": label},
                }
                owner = {**device(), "nk": device_key, "nm": parent}
                await self.deliver(page(metadata=[meta], devices=[owner]))
                sensor = factory(self.hub, ENTITY)
                self.assertEqual(sensor.name, expected)
                self.assertTrue(sensor.has_entity_name)
                self.assertEqual(
                    sensor.unique_id,
                    f"hub-test:{ENTITY}"
                    + (":cp:1" if factory is WorltyGasValve else ""),
                )
                await self.deliver(
                    page(
                        metadata=[
                            {
                                **meta,
                                "rv": 11,
                                "nm": "사용자 이름",
                                "dn": {"ko": "사용자 이름"},
                            }
                        ],
                        delta=True,
                    )
                )
                self.assertEqual(sensor.name, "사용자 이름")
                self.assertFalse(sensor.has_entity_name)

    async def test_hub_name_channels_and_heating(self):
        """Never infer a room from a channel index. Preserve complete custom labels."""
        from custom_components.worlty_core.switch import WorltySwitch

        self.hass.config.language = "ko"
        for device_key, name, kind, cls, key, number, reported, expected in (
            (
                "device.light.group",
                "거실 조명",
                3,
                0,
                "entity.light.default",
                "3-1",
                "조명 3-1",
                "1번",
            ),
            (
                "device.light.group",
                "거실 조명",
                3,
                2,
                "entity.light.group",
                "3",
                "전체 조명 3",
                "전체",
            ),
            (
                "device.light.group",
                "거실 조명",
                3,
                0,
                "entity.light.default",
                "3-2",
                "식탁",
                "식탁",
            ),
            (
                "device.outlet.group",
                "서재 콘센트",
                4,
                1,
                "entity.switch.outlet",
                "2",
                "콘센트 3-2",
                "2번",
            ),
            (
                "device.outlet.group",
                "서재 콘센트",
                4,
                1,
                "entity.switch.outlet_power",
                "",
                "서재 콘센트",
                "전체",
            ),
            (
                "device.boiler",
                "보일러",
                8,
                1,
                "entity.climate.boiler",
                "거실",
                "보일러 거실",
                "거실 난방",
            ),
            (
                "device.boiler",
                "보일러",
                8,
                1,
                "entity.climate.boiler",
                "0",
                "보일러 0",
                "0번 난방",
            ),
            (
                "device.boiler",
                "보일러",
                8,
                1,
                "entity.climate.boiler.group",
                "",
                "보일러 전체",
                "전체 난방",
            ),
        ):
            with self.subTest(key=key, reported=reported):
                self.hub._device_sync.__init__(self.hub.model)
                meta = {
                    **entity({"1": POWER}, kind=kind, klass=cls),
                    "nk": key,
                    "ns": number,
                    "dn": {"ko": reported},
                }
                await self.deliver(
                    page(
                        metadata=[meta],
                        devices=[{**device(), "nk": device_key, "nm": name, "ns": "3"}],
                    )
                )
                item = {3: WorltyLight, 4: WorltySwitch, 8: WorltyClimate}[kind](
                    self.hub, ENTITY
                )
                self.assertEqual(item.name, expected)
                self.assertEqual(item.unique_id, f"hub-test:{ENTITY}")

    async def test_hub_outlet_power_channels_and_event_names(self):
        """Distinguish group power, channels and events without changing aliases."""
        from custom_components.worlty_core.naming import hub_entity_name

        for parent, domain, key, label, expected in (
            ("outlet.group", "switch", "switch.outlet_power", "콘센트 0-1", "1번"),
            ("outlet.group", "switch", "switch.outlet_power", "콘센트 0", "전체"),
            ("outlet.group", "switch", "switch.outlet_power", "싱크대", "싱크대"),
            (
                "elevator",
                "event",
                "event.elevator_status",
                "엘리베이터 상태",
                "운행 이벤트",
            ),
            (
                "elevator.uss",
                "sensor",
                "sensor.elevator_floor_uss",
                "현관 엘리베이터 층수",
                "현재 층",
            ),
            (
                "elevator.uss",
                "event",
                "event.elevator_status_uss",
                "현관 엘리베이터 상태",
                "운행 이벤트",
            ),
            (
                "interphone",
                "event",
                "event.interphone.home.event",
                "세대현관 상태",
                "세대현관 이벤트",
            ),
            (
                "interphone",
                "event",
                "event.interphone.apartment.event",
                "공동현관 상태",
                "공동현관 이벤트",
            ),
            (
                "interphone",
                "event",
                "event.interphone.home.event",
                "현관 알림",
                "현관 알림",
            ),
        ):
            with self.subTest(label=label):
                resource = SimpleNamespace(
                    device_id=DEVICE,
                    entity_class=0,
                    metadata={"name_key": "entity." + key},
                )
                parent_meta = {"name_key": "device." + parent}
                self.assertEqual(
                    hub_entity_name(resource, parent_meta, domain, label, "ko"),
                    expected,
                )
                resource.metadata["name"] = label
                self.assertEqual(
                    hub_entity_name(resource, parent_meta, domain, label, "ko"), label
                )

    async def test_hub_name_interphone_modes_and_custom_labels(self):
        """Keep the entrance, action and unique mode IDs, including in English."""
        from custom_components.worlty_core.switch import WorltyInterphoneModeSwitch

        caps = {"26": {"vt": 3, "ac": 3, "ed": 33, "ev": [0, 1, 2, 3]}}
        for entrance, ko, en in (
            ("home", "세대현관", "Home entrance"),
            ("apartment", "공동현관", "Building entrance"),
        ):
            self.hub._device_sync.__init__(self.hub.model)
            row = {
                **entity(caps, kind=7, klass=7),
                "nk": f"entity.setting.interphone.{entrance}.mode",
                "dn": {"ko": ko + " 모드", "en": en + " mode"},
            }
            await self.deliver(
                page(metadata=[row], devices=[{**device(), "nk": "device.interphone"}])
            )
            for i, (kr, eng) in enumerate(
                (
                    ("열기예약", "Open once"),
                    ("자동열기", "Auto open"),
                    ("거절", "Reject"),
                ),
                1,
            ):
                item = WorltyInterphoneModeSwitch(self.hub, ENTITY, i)
                for lang, expected in (("ko", ko + " " + kr), ("en", en + " " + eng)):
                    self.hass.config.language = lang
                    self.assertEqual(item.name, expected)
                    self.assertEqual(
                        item.unique_id, f"hub-test:{ENTITY}:cp:26:mode:{i}"
                    )
            await self.deliver(
                page(
                    metadata=[
                        {**row, "rv": 11, "nm": "My door", "dn": {"en": "My door"}}
                    ],
                    delta=True,
                )
            )
            self.assertEqual(item.name, "My door · Reject")

    async def test_hub_name_unique_channels_and_unrelated_aliases(self):
        """Explicit aliases and multiple controllers on one device stay distinct."""
        self.hass.config.language = "ko"
        caps = {"1": POWER}

        def ac(ident, number, **extra):
            return {
                **entity(caps, kind=8, klass=2, ident=ident),
                "nk": "entity.climate.air_conditioner",
                "ns": str(number),
                "dn": {"ko": f"에어컨 {number}"},
                **extra,
            }

        await self.deliver(
            page(
                metadata=[ac(ENTITY, 1), ac(OTHER, 2)],
                devices=[{**device(), "nk": "device.air_conditioner", "nm": "실내기"}],
            )
        )
        self.assertEqual(
            [WorltyClimate(self.hub, i).name for i in (ENTITY, OTHER)],
            ["에어컨 1", "에어컨 2"],
        )
        for i, label in enumerate(("장치 오류 확인", "  온도 모드  "), 11):
            await self.deliver(
                page(
                    metadata=[ac(ENTITY, 1, rv=i, dn={"ko": label}, nm=label)],
                    delta=True,
                )
            )
            self.assertEqual(WorltyClimate(self.hub, ENTITY).name, label)

    async def test_hub_name_english_and_device_only_updates(self):
        """Changing only the parent must not leave a stale name or change identity."""
        from custom_components.worlty_core.binary_sensor import WorltyBinarySensor

        meta = {
            **entity({"11": POWER}, kind=1, klass=7),
            "nk": "entity.binary.air_conditioner.device_fault",
            "dn": {"en": "Air conditioner 3 Device fault", "ko": "에어컨 3 장치 오류"},
        }
        owner = {
            **device(),
            "nk": "device.air_conditioner.indoor_unit",
            "nm": "Living AC",
        }
        await self.deliver(page(metadata=[meta], devices=[owner]))
        item = WorltyBinarySensor(self.hub, ENTITY)
        self.assertEqual(item.name, "Fault")
        self.hass.config.language = "ko"
        self.assertEqual(item.name, "오류")
        await self.deliver(
            page(devices=[{**owner, "rv": 11, "nk": "device.unknown"}], delta=True)
        )
        self.assertEqual(item.name, "에어컨 3 장치 오류")
        self.assertEqual(item.unique_id, f"hub-test:{ENTITY}")
