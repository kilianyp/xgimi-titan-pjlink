"""One manual navigation key, guarded delivery, release and truthful diagnostics."""

import asyncio
from unittest.mock import patch

import pytest
from dbus_fast import DBusError, Variant

from custom_components.xgimi_titan_pjlink.bluetooth.dbus import DEVICE, ProbeError
from custom_components.xgimi_titan_pjlink.bluetooth.probe import BluetoothProbe

from .fake_bluez import ADAPTER_PATH, DEVICE_PATH, PROJECTOR, FakeBlueZ

DOWN = bytes.fromhex("0000510000000000")
RELEASE = bytes(8)


@pytest.fixture
async def ready_session():
    bus = FakeBlueZ()
    probe = BluetoothProbe("navigation", PROJECTOR, "hci0", bus_factory=lambda: bus)
    await probe.async_start()
    bus.emit_device(Connected=True, Paired=True, Bonded=True, ServicesResolved=True)
    app = probe._application
    app.keyboard.ReadValue({"device": Variant("o", DEVICE_PATH)})
    app.keyboard.StartNotify()
    app.consumer.StartNotify()
    assert probe.data["hid_ready"]
    yield probe, bus, app.keyboard
    await probe.async_stop()


async def test_navigation_has_100ms_down_and_release(ready_session):
    probe, _, keyboard = ready_session
    loop = asyncio.get_running_loop()
    values = []
    with patch.object(
        keyboard,
        "emit_properties_changed",
        side_effect=lambda data: values.append((loop.time(), data["Value"])),
    ):
        await probe.async_test_down_arrow()
    assert [value for _, value in values] == [DOWN, RELEASE]
    assert values[1][0] - values[0][0] >= 0.09
    assert keyboard.Value == RELEASE
    assert probe.data["navigation_test"] == {
        "attempts": 1,
        "result": "queued",
        "press_queued": True,
        "release_queued": True,
        "error": None,
    }


async def test_navigation_commands_do_not_overlap(ready_session):
    probe, _, keyboard = ready_session
    values = []
    with patch.object(
        keyboard,
        "emit_properties_changed",
        side_effect=lambda data: values.append(data["Value"]),
    ):
        await asyncio.gather(
            probe.async_test_down_arrow(), probe.async_test_down_arrow()
        )
    assert values == [DOWN, RELEASE, DOWN, RELEASE]
    assert probe.data["navigation_test"]["attempts"] == 2


@pytest.mark.parametrize(
    "problem",
    [
        "disconnected",
        "unbonded",
        "unsubscribed",
        "other_peer",
        "expired",
        "daemon",
        "stopped",
    ],
)
async def test_navigation_rejects_stale_or_unsafe_ready_state(ready_session, problem):
    probe, bus, keyboard = ready_session
    if problem == "disconnected":
        bus.objects[DEVICE_PATH][DEVICE]["Connected"] = False
    elif problem == "unbonded":
        bus.objects[DEVICE_PATH][DEVICE]["Bonded"] = False
    elif problem == "unsubscribed":
        keyboard.StopNotify()
    elif problem == "other_peer":
        bus.emit_device(ADAPTER_PATH + "/dev_00_00_00_00_00_00", Connected=True)
    elif problem == "expired":
        probe._deadline = 0
    elif problem == "daemon":
        bus.owner = ":1.99"
    else:
        await probe.async_stop()
    with patch.object(keyboard, "emit_properties_changed") as emitted:
        with pytest.raises(ProbeError):
            await probe.async_test_down_arrow()
    emitted.assert_not_called()
    assert not probe.data["navigation_test"]["press_queued"]


async def test_navigation_rechecks_deadline_after_snapshot(ready_session):
    probe, bus, keyboard = ready_session
    original_get = bus.get_objects

    async def expire_during_snapshot():
        objects = await original_get()
        probe._deadline = 0
        return objects

    bus.get_objects = expire_during_snapshot
    with patch.object(keyboard, "emit_properties_changed") as emitted:
        with pytest.raises(ProbeError, match="window ended"):
            await probe.async_test_down_arrow()
    emitted.assert_not_called()


async def test_cancel_after_key_down_attempts_release(ready_session):
    probe, _, keyboard = ready_session
    values = []
    pressed = asyncio.Event()

    def emitted(data):
        values.append(data["Value"])
        pressed.set()

    with patch.object(keyboard, "emit_properties_changed", side_effect=emitted):
        task = asyncio.create_task(probe.async_test_down_arrow())
        await pressed.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert values == [DOWN, RELEASE]
    assert probe.data["navigation_test"]["result"] == "cancelled"
    assert probe.data["navigation_test"]["release_queued"]


async def test_stop_waits_for_release_before_removing_services(ready_session):
    probe, bus, keyboard = ready_session
    pressed = asyncio.Event()
    values = []

    def emitted(data):
        values.append(data["Value"])
        assert bus.exported
        pressed.set()

    with patch.object(keyboard, "emit_properties_changed", side_effect=emitted):
        task = asyncio.create_task(probe.async_test_down_arrow())
        await pressed.wait()
        await probe.async_stop()
        await task
    assert values == [DOWN, RELEASE]
    assert not bus.exported
    assert probe.data["last_active_observation"]["hid_ready"]
    assert probe.data["hid_ready"] is False
    assert probe.data["end_reason"] == "stopped"


async def test_connection_change_during_tap_is_recorded(ready_session):
    probe, bus, keyboard = ready_session
    values = []

    def emitted(data):
        values.append(data["Value"])
        if data["Value"] == DOWN:
            bus.emit_device(Connected=False)

    with patch.object(keyboard, "emit_properties_changed", side_effect=emitted):
        with pytest.raises(ProbeError, match="Connection changed"):
            await probe.async_test_down_arrow()
    assert values == [DOWN]
    assert keyboard.Value == RELEASE
    assert (
        probe.data["navigation_test"]["result"] == "release_skipped_connection_changed"
    )
    assert not probe.data["last_active_observation"]["projector_connected"]


async def test_ambiguous_press_failure_still_attempts_release(ready_session):
    probe, _, keyboard = ready_session
    values = []

    def emitted(data):
        values.append(data["Value"])
        if data["Value"] == DOWN:
            raise RuntimeError("Notification failed")

    with patch.object(keyboard, "emit_properties_changed", side_effect=emitted):
        with pytest.raises(ProbeError, match="Notification failed"):
            await probe.async_test_down_arrow()
    assert values == [DOWN, RELEASE]
    assert probe.data["navigation_test"]["release_queued"]


async def test_release_failure_surfaces_as_action_error(ready_session):
    probe, _, keyboard = ready_session

    def emitted(data):
        if data["Value"] == RELEASE:
            raise RuntimeError("Release failed")

    with patch.object(keyboard, "emit_properties_changed", side_effect=emitted):
        with pytest.raises(ProbeError, match="Release failed"):
            await probe.async_test_down_arrow()
    assert probe.data["navigation_test"]["result"] == "release_failed"


async def test_notify_input_checks_subscription_and_report_size(ready_session):
    _, _, keyboard = ready_session
    with pytest.raises(DBusError):
        keyboard.notify_input(bytes(9))
    keyboard.StopNotify()
    with pytest.raises(DBusError):
        keyboard.notify_input(DOWN)


async def test_poll_observation_records_disconnect_and_subscription_loss(ready_session):
    probe, bus, keyboard = ready_session
    keyboard.StopNotify()
    assert any(
        e["event"] == "HID.KeyboardSubscribed" and e["result"] == "false"
        for e in probe.data["bluetooth_events"]
    )
    bus.objects[DEVICE_PATH][DEVICE]["Connected"] = False
    await probe._read_adapter()
    probe._observe_connection()
    assert any(
        e["event"] == "Device1.Connected" and e["result"] == "false"
        for e in probe.data["bluetooth_events"]
    )
    assert not probe.data["last_active_observation"]["projector_connected"]
    await probe.async_stop()
    assert not probe.data["last_active_observation"]["projector_connected"]
