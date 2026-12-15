"""Explicit target bonding, scoped authorization and durable error evidence."""

import asyncio
import json
from unittest.mock import patch

import pytest
from dbus_fast import DBusError, Variant

from custom_components.xgimi_titan_pjlink.bluetooth.agent import PairingAgent
from custom_components.xgimi_titan_pjlink.bluetooth.dbus import (
    ADAPTER,
    DEVICE,
    ProbeError,
)
from custom_components.xgimi_titan_pjlink.bluetooth.probe import BluetoothProbe
from custom_components.xgimi_titan_pjlink.bluetooth.profile import uuid16

from .fake_bluez import ADAPTER_PATH, DEVICE_PATH, PROJECTOR, FakeBlueZ


@pytest.fixture
async def session():
    bus = FakeBlueZ()
    probe = BluetoothProbe("bonding", PROJECTOR, "hci0", bus_factory=lambda: bus)
    await probe.async_start()
    yield probe, bus
    await probe.async_stop()


def _agent(bus):
    return next(obj for obj in bus.exported.values() if isinstance(obj, PairingAgent))


async def test_short_connection_initiates_pair_without_waiting_for_poll(session):
    probe, bus = session
    assert probe.data["bonding_attempts"] == 0
    assert probe.data["agent_registered"]
    assert not probe.data["default_agent_requested"]
    bus.emit_device(Connected=True)
    await probe._bond_task
    calls = [call for call in bus.calls if call[0] == "pair"]
    assert len(calls) == 1
    assert calls[0][1:3] == (DEVICE_PATH, bus.owner)
    assert 0 < calls[0][3] <= 30
    assert probe.data["bonding_status"] == "request_succeeded"
    assert not probe.data["projector_bonded"]  # A method return is not bond proof.
    assert not probe.data["hid_ready"]
    bus.emit_device(Paired=True, Bonded=True, ServicesResolved=True)
    probe._application.keyboard.ReadValue({"device": Variant("o", DEVICE_PATH)})
    probe._application.keyboard.StartNotify()
    probe._application.consumer.StartNotify()
    assert probe.data["hid_ready"]
    bus.emit_device(Connected=False)
    assert not probe.data["hid_ready"]
    events = probe.data["bluetooth_events"]
    assert {e["event"] for e in events} >= {
        "Device1.Pair",
        "Device1.Connected",
        "Device1.Paired",
        "Device1.Bonded",
    }
    assert all(e["elapsed_ms"] >= 0 for e in events)


async def test_no_pair_for_other_devices_or_existing_bonds(session):
    probe, bus = session
    bus.emit_device(ADAPTER_PATH + "/dev_00_00_00_00_00_00", Connected=True)
    assert probe._bond_task is None
    bus.emit_device(Connected=True, Paired=True, Bonded=True)
    assert probe._bond_task is None
    assert probe.data["bonding_attempts"] == 0
    assert probe.data["other_connected_devices"] == 1


@pytest.mark.parametrize(
    ("name", "status"),
    [
        ("org.bluez.Error.AuthenticationFailed", "failed"),
        ("org.bluez.Error.AuthenticationRejected", "failed"),
        ("org.bluez.Error.AuthenticationCanceled", "failed"),
        ("org.bluez.Error.AuthenticationTimeout", "failed"),
        ("org.bluez.Error.InProgress", "in_progress_elsewhere"),
        ("org.bluez.Error.AlreadyExists", "already_exists"),
    ],
)
async def test_bluez_reply_is_preserved_and_pair_not_repeated(session, name, status):
    probe, bus = session
    bus.objects[DEVICE_PATH][DEVICE]["Alias"] = "Private living room"
    bus.failures["pair"] = ProbeError(
        f"{name} {PROJECTOR} {DEVICE_PATH} Private living room",
        error_name=name,
        operation="Pair",
    )
    bus.emit_device(Connected=True)
    await probe._bond_task
    assert probe.data["bonding_status"] == status
    error = probe.data["bluez_errors"][-1]
    assert error["name"] == name and error["operation"] == "Pair"
    text = json.dumps(probe.data)
    assert (
        PROJECTOR not in text
        and "11_22" not in text
        and "Private living room" not in text
    )
    assert not probe.data["hid_ready"]
    bus.emit_device(Connected=False)
    bus.emit_device(Connected=True)
    await asyncio.sleep(0)
    assert len([call for call in bus.calls if call[0] == "pair"]) == 1
    await probe.async_stop()
    assert probe.data["bluez_errors"][-1] == error


async def test_local_rpc_timeout_is_distinct_from_bluez_error(session):
    probe, bus = session
    bus.failures["pair"] = TimeoutError()
    bus.emit_device(Connected=True)
    await probe._bond_task
    assert probe.data["bonding_status"] == "timed_out"
    assert (
        probe.data["bluez_errors"][-1]["name"] == "org.freedesktop.DBus.Error.Timeout"
    )
    assert probe.data["bonding_attempts"] == 1


async def test_connection_lost_before_pair_never_connects_outbound(session):
    probe, bus = session
    bus.emit_device(Connected=True)
    bus.emit_device(Connected=False)
    await probe._bond_task
    assert probe.data["bonding_status"] == "connection_lost_before_request"
    assert not any(call[0] == "pair" for call in bus.calls)


async def test_daemon_restart_before_pair_never_uses_new_owner(session):
    probe, bus = session
    bus.emit_device(Connected=True)
    bus.owner = ":1.99"
    await probe._bond_task
    assert probe.data["bonding_attempts"] == 0
    assert "restarted" in probe.data["last_error"]


async def test_bond_arriving_before_request_is_respected(session):
    probe, bus = session
    bus.emit_device(Connected=True)
    bus.objects[DEVICE_PATH][DEVICE]["Bonded"] = True
    await probe._bond_task
    assert probe.data["bonding_status"] == "bond_already_present"
    assert not any(call[0] == "pair" for call in bus.calls)


async def test_agent_accepts_only_active_target_and_hid_service(session):
    probe, bus = session
    agent = _agent(bus)
    agent.RequestAuthorization(DEVICE_PATH)
    agent.AuthorizeService(DEVICE_PATH, uuid16(0x1812))
    with pytest.raises(DBusError, match="rejected_target"):
        agent.RequestAuthorization(ADAPTER_PATH + "/dev_00_00_00_00_00_00")
    with pytest.raises(DBusError, match="rejected_service"):
        agent.AuthorizeService(DEVICE_PATH, uuid16(0x1101))
    with patch(
        "custom_components.xgimi_titan_pjlink.bluetooth.probe.monotonic",
        return_value=probe._deadline + 1,
    ):
        with pytest.raises(DBusError, match="rejected_target"):
            agent.RequestAuthorization(DEVICE_PATH)
    await probe.async_stop()
    with pytest.raises(DBusError, match="rejected_target"):
        agent.RequestAuthorization(DEVICE_PATH)


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("RequestConfirmation", (123456,)),
        ("RequestPinCode", ()),
        ("RequestPasskey", ()),
        ("DisplayPinCode", ("123456",)),
        ("DisplayPasskey", (123456, 2)),
    ],
)
async def test_interactive_prompts_are_rejected_without_recording_pin(
    session, method, args
):
    probe, bus = session
    with pytest.raises(DBusError, match="interactive_prompt"):
        getattr(_agent(bus), method)(DEVICE_PATH, *args)
    text = json.dumps(probe.data)
    assert "123456" not in text and PROJECTOR not in text
    assert "interactive PIN" in probe.data["last_error"]
    assert probe.data["bluetooth_events"][-1]["event"] == f"Agent1.{method}"


async def test_agent_cancel_and_release_are_recorded(session):
    probe, bus = session
    agent = _agent(bus)
    agent.Cancel()
    agent.Release()
    assert not probe.data["agent_registered"]
    with pytest.raises(DBusError):
        agent.RequestAuthorization(DEVICE_PATH)
    assert any(e["result"] == "released" for e in probe.data["bluetooth_events"])


async def test_stop_cancels_wait_and_disconnects_own_pending_pair(session):
    probe, bus = session
    bus.pair_gate = asyncio.Event()
    bus.emit_device(Connected=True)
    await asyncio.sleep(0)
    task = probe._bond_task
    assert probe.data["bonding_status"] == "pending"
    assert bus.pair_pending
    await probe.async_stop()
    assert task.cancelled()
    assert probe.data["bonding_status"] == "cancelled"
    assert not bus.pair_pending and not bus.exported and bus.device_changed is None
    assert not probe.data["agent_registered"]
    assert probe.data["pairing_settings_restored"]
    assert bus.calls[-1] == ("disconnect",)


async def test_window_expiry_disposes_pair_wait_and_agent():
    bus = FakeBlueZ()
    bus.pair_gate = asyncio.Event()
    probe = BluetoothProbe(
        "expires", PROJECTOR, "hci0", bus_factory=lambda: bus, seconds=1
    )
    await probe.async_start()
    bus.emit_device(Connected=True)
    await probe._task
    assert probe.data["state"] == "completed"
    assert probe.data["bonding_status"] == "cancelled"
    assert not bus.pair_pending and not bus.exported
    assert bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] is False


@pytest.mark.parametrize("stage", ["register_agent", "watch_devices"])
async def test_agent_or_signal_registration_failure_cleans_up(stage):
    bus = FakeBlueZ()
    bus.failures[stage] = ProbeError(
        "Denied", error_name="org.freedesktop.DBus.Error.AccessDenied", operation=stage
    )
    probe = BluetoothProbe("denied", PROJECTOR, "hci0", bus_factory=lambda: bus)
    with pytest.raises(ProbeError):
        await probe.async_start()
    assert not bus.exported and bus.device_changed is None
    assert not probe.data["agent_registered"]
    assert (
        probe.data["bluez_errors"][-1]["name"]
        == "org.freedesktop.DBus.Error.AccessDenied"
    )
    assert any(call[0] == "unregister_agent" for call in bus.calls)


async def test_cleanup_agent_failure_does_not_skip_other_cleanup(session):
    probe, bus = session
    bus.failures["unregister_agent"] = ProbeError(
        "Unregister denied",
        error_name="org.bluez.Error.Failed",
        operation="UnregisterAgent",
    )
    await probe.async_stop()
    assert not bus.exported
    assert probe.data["pairing_settings_restored"]
    assert probe.data["bluez_errors"][-1]["operation"] == "UnregisterAgent"


async def test_event_history_is_bounded_and_device_removed_clears_readiness(session):
    probe, bus = session
    bus.emit_device(Connected=True, Paired=True, Bonded=True)
    probe._device_changed(DEVICE_PATH, None)
    assert not probe.data["projector_connected"]
    for _ in range(100):
        _agent(bus).Cancel()
    assert len(probe.data["bluetooth_events"]) == 64
    assert probe.data["events_dropped"] > 0


async def test_successful_pair_reply_is_not_overwritten_by_verification_error(session):
    probe, bus = session
    original_pair = bus.pair

    async def pair_then_read_fails(*args, **kwargs):
        await original_pair(*args, **kwargs)
        bus.failures["get_objects"] = ProbeError(
            "Cannot read bond state",
            error_name="org.bluez.Error.Failed",
            operation="GetManagedObjects",
        )

    bus.pair = pair_then_read_fails
    bus.emit_device(Connected=True)
    await probe._bond_task
    assert probe.data["bonding_status"] == "request_succeeded"
    assert not probe.data["projector_bonded"]
    assert probe.data["bluez_errors"][-1]["operation"] == "GetManagedObjects"
