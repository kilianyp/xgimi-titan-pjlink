"""Exercise the peripheral experiment without requiring physical Bluetooth."""

import asyncio
import json
from unittest.mock import Mock, patch

import pytest
from dbus_fast import DBusError, Variant

from custom_components.xgimi_titan_pjlink.bluetooth.dbus import (
    ADAPTER,
    ADVERTISING_MANAGER,
    DEVICE,
    GATT_MANAGER,
    ProbeError,
    unpack,
)
from custom_components.xgimi_titan_pjlink.bluetooth.gatt import (
    Advertisement,
    GattApplication,
    GattCharacteristic,
    ReportReference,
)
from custom_components.xgimi_titan_pjlink.bluetooth.probe import BluetoothProbe
from custom_components.xgimi_titan_pjlink.bluetooth.profile import (
    HID_REPORT_MAP,
    PNP_ID,
    normalize_address,
    redact_error,
    uuid16,
)

from .fake_bluez import (
    ADAPTER_ADDRESS,
    ADAPTER_PATH,
    DEVICE_PATH,
    PROJECTOR,
    FakeBlueZ,
)


@pytest.fixture
async def probe():
    bus = FakeBlueZ()
    backend = BluetoothProbe("test_entry", PROJECTOR, "hci0", bus_factory=lambda: bus)
    yield backend, bus
    await backend.async_stop()


def test_profile_and_dbus_signatures():
    app = GattApplication("/test", lambda _: None, lambda: None)
    objects = app.GetManagedObjects.__wrapped__(app)
    assert len(objects) == 14
    assert app.introspect().methods[0].out_signature == "a{oa{sa{sv}}}"
    assert len(HID_REPORT_MAP) == 55
    assert PNP_ID.hex() == "020d0043380300"
    assert app.keyboard.Value == bytes(8)
    assert app.consumer.Value == bytes(6)
    references = [obj for obj in app.objects if isinstance(obj, ReportReference)]
    assert [obj.ReadValue.__wrapped__(obj, {}) for obj in references] == [
        b"\x01\x01",
        b"\x02\x01",
    ]
    assert all(obj.UUID != uuid16(0x2902) for obj in app.objects)
    for char in (app.keyboard, app.consumer):
        assert "encrypt-notify" in char.Flags
        assert char.introspect().methods[0].in_signature == "a{sv}"
    ad = Advertisement("/test/ad", 120, lambda: None)
    assert ad.Type == "peripheral"
    assert ad.LocalName == "HA Titan Remote"
    assert ad.Timeout == 120
    assert ad.ServiceUUIDs == [uuid16(0x1812)]
    assert ad.Discoverable
    assert ad.Appearance == 0x0180


def test_characteristic_read_write_and_notifications():
    authorized = Mock()
    changed = Mock()
    app = GattApplication("/test", authorized, changed)
    char = app.keyboard
    emitted = Mock()
    with patch.object(char, "emit_properties_changed", emitted):
        char.StartNotify()
        assert char.Notifying
        assert char.ReadValue.__wrapped__(char, {"offset": Variant("q", 2)}) == bytes(6)
        char.StopNotify()
    assert emitted.call_args_list[0].args == ({"Notifying": True},)
    assert char.Value == bytes(8)  # No input notifications, including key releases.
    assert changed.call_count == 2
    with pytest.raises(DBusError, match="Invalid read offset"):
        char.ReadValue({"offset": Variant("q", 9)})
    with pytest.raises(DBusError, match="Unsupported write"):
        char.WriteValue(b"\x01", {})
    for obj in app.objects:
        if isinstance(obj, GattCharacteristic) and obj.UUID in (
            uuid16(0x2A4C),
            uuid16(0x2A4E),
        ):
            obj.WriteValue(b"\x01", {})
    authorized.assert_called()


@pytest.mark.parametrize(
    "value", ["", "aa-bb-cc-dd-ee-ff", "gg:00:00:00:00:00", "11:22:33"]
)
def test_invalid_address(value):
    with pytest.raises(ValueError):
        normalize_address(value)


def test_redaction_and_unpack():
    assert normalize_address(" aa:bb:cc:dd:ee:ff ") == ADAPTER_ADDRESS
    text = redact_error(f"{PROJECTOR} at {DEVICE_PATH}")
    assert PROJECTOR not in text and "11_22" not in text
    assert unpack({"x": Variant("as", ["a"])}) == {"x": ["a"]}


async def test_inspection_is_read_only(probe):
    backend, bus = probe
    await backend.async_inspect()
    assert [call[0] for call in bus.calls] == ["connect", "get_objects"]
    assert backend.data["state"] == "idle"
    assert backend.adapter_address == ADAPTER_ADDRESS
    assert backend.data["adapters"][0]["discovering"]
    assert backend.data["power_commands_available"] is False
    assert PROJECTOR not in json.dumps(backend.data)
    assert ADAPTER_ADDRESS not in json.dumps(backend.data)
    snapshot = backend.data
    snapshot["adapters"].clear()
    assert backend.data["adapters"]


async def test_start_stop_and_preserve_shared_adapter(probe):
    backend, bus = probe
    before = json.dumps(bus.objects, sort_keys=True)
    await backend.async_start()
    assert len(bus.exported) == 17
    assert backend.data["state"] == "advertising"
    assert backend.data["pairable_at_start"] is False
    assert backend.data["discovery_at_start"] is True
    calls = len(bus.calls)
    await backend.async_start()  # Double press doesn't register twice.
    await backend.async_inspect()  # Entity refresh cannot reset an active test.
    assert len(bus.calls) == calls
    await backend.async_stop()
    assert not bus.exported
    assert backend.data["state"] == "stopped"
    assert not backend.data["gatt_registered"]
    assert backend.data["checks_observed"] == [
        "gatt_registration",
        "pairing_agent_registration",
        "connectable_advertisement_registration",
        "adapter_pairable",
    ]
    methods = [call[0] for call in bus.calls]
    assert methods.index("register_application") < methods.index(
        "register_advertisement"
    )
    assert methods.index("unregister_advertisement") < methods.index(
        "unregister_application"
    )
    assert json.dumps(bus.objects, sort_keys=True) == before


@pytest.mark.parametrize(
    "problem", ["off", "gatt", "advertising", "busy", "role", "missing"]
)
async def test_capability_gate(probe, problem):
    backend, bus = probe
    adapter = bus.objects[ADAPTER_PATH]
    if problem == "off":
        adapter[ADAPTER]["Powered"] = False
    elif problem == "gatt":
        del adapter[GATT_MANAGER]
    elif problem == "advertising":
        del adapter[ADVERTISING_MANAGER]
    elif problem == "busy":
        adapter[ADVERTISING_MANAGER]["ActiveInstances"] = 1
    elif problem == "role":
        adapter[ADAPTER]["Roles"] = ["central"]
    else:
        del bus.objects[ADAPTER_PATH]
    with pytest.raises(ProbeError):
        await backend.async_start()
    assert backend.data["state"] == "error"
    assert not bus.exported
    assert not any(call[0].startswith("register_") for call in bus.calls)


async def test_adapter_identity_survives_renumbering(probe):
    backend, bus = probe
    await backend.async_inspect()
    bus.objects["/org/bluez/hci3"] = bus.objects.pop(ADAPTER_PATH)
    bus.objects[ADAPTER_PATH] = {
        ADAPTER: {"Address": "00:00:00:00:00:00", "Powered": True}
    }
    await backend.async_start()
    assert backend.data["selected_adapter"] == "hci3"
    assert any(
        call[1] == "/org/bluez/hci3"
        for call in bus.calls
        if call[0] == "register_application"
    )


async def test_only_one_probe_per_adapter(probe):
    backend, _ = probe
    second_bus = FakeBlueZ()
    second = BluetoothProbe(
        "other", "00:11:22:33:44:55", "hci0", bus_factory=lambda: second_bus
    )
    try:
        await backend.async_start()
        with pytest.raises(ProbeError, match="Another Titan test"):
            await second.async_start()
        assert backend.data["advertisement_registered"]
        await backend.async_stop()
        await second.async_start()
        assert second.data["advertisement_registered"]
    finally:
        await second.async_stop()


async def test_target_authorization_and_hid_readiness(probe):
    backend, bus = probe
    await backend.async_start()
    app = backend._application
    with pytest.raises(DBusError, match="configured projector"):
        app.keyboard.ReadValue({})
    with pytest.raises(DBusError):
        app.keyboard.ReadValue(
            {"device": Variant("o", ADAPTER_PATH + "/dev_00_00_00_00_00_00")}
        )
    target = bus.objects[DEVICE_PATH][DEVICE]
    target.update(Connected=True, Paired=True, Bonded=True)
    backend._objects = await bus.get_objects()
    backend._observe_connection()
    assert backend.data["projector_connected"]
    assert not backend.data["hid_ready"]
    app.keyboard.ReadValue({"device": Variant("o", DEVICE_PATH)})
    app.keyboard.StartNotify()
    assert not backend.data["hid_ready"]
    app.consumer.StartNotify()
    assert backend.data["hid_ready"]
    assert (
        "hid_subscriptions_with_exclusive_target_connection"
        in backend.data["checks_observed"]
    )
    # StartNotify has no peer parameter; another connection prevents attribution.
    other = ADAPTER_PATH + "/dev_00_00_00_00_00_00"
    bus.objects[other] = {DEVICE: {"Connected": True}}
    backend._objects = await bus.get_objects()
    backend._observe_connection()
    assert not backend.data["hid_ready"]
    del bus.objects[other]
    target["Connected"] = False
    backend._objects = await bus.get_objects()
    backend._observe_connection()
    assert not app.keyboard.Notifying
    assert not backend.data["target_read_observed"]
    assert "power_state" not in backend.data


async def test_bond_loss_invalidates_subscriptions(probe):
    backend, bus = probe
    await backend.async_start()
    target = bus.objects[DEVICE_PATH][DEVICE]
    target.update(Connected=True, Paired=True, Bonded=True)
    backend._objects = await bus.get_objects()
    backend._observe_connection()
    backend._application.keyboard.StartNotify()
    target["Bonded"] = False
    backend._objects = await bus.get_objects()
    backend._observe_connection()
    assert not backend.data["keyboard_subscribed"]


@pytest.mark.parametrize("stage", ["register_application", "register_advertisement"])
async def test_failed_registration_cleans_up_and_redacts(probe, stage):
    backend, bus = probe
    bus.failures[stage] = ProbeError(f"Denied {PROJECTOR} {DEVICE_PATH}")
    with pytest.raises(ProbeError) as error:
        await backend.async_start()
    assert PROJECTOR not in str(error.value)
    assert "11_22" not in json.dumps(backend.data)
    assert not bus.exported
    assert any(call[0] == "unregister_application" for call in bus.calls)
    if stage == "register_advertisement":
        assert any(call[0] == "unregister_advertisement" for call in bus.calls)


async def test_cleanup_keeps_going_after_errors(probe):
    backend, bus = probe
    await backend.async_start()
    for stage in ("unregister_advertisement", "unregister_application", "unexport"):
        bus.failures[stage] = ProbeError(f"Lost {PROJECTOR}")
    await backend.async_stop()
    assert not bus.exported
    assert len(backend.data["cleanup_errors"]) == 19
    assert PROJECTOR not in json.dumps(backend.data)
    assert bus.calls[-1] == ("disconnect",)


async def test_cancel_during_registration(probe):
    backend, bus = probe
    entered = asyncio.Event()

    async def blocked(*_):
        entered.set()
        await asyncio.Event().wait()

    bus.register_advertisement = blocked
    task = asyncio.create_task(backend.async_start())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert backend.data["state"] == "stopped"
    assert not bus.exported
    assert any(call[0] == "unregister_advertisement" for call in bus.calls)


async def test_window_expires_without_commands():
    bus = FakeBlueZ()
    backend = BluetoothProbe(
        "timeout", PROJECTOR, "hci0", bus_factory=lambda: bus, seconds=1
    )
    await backend.async_start()
    await backend._task
    assert backend.data["state"] == "completed"
    assert not bus.exported
    assert all("notify" not in call[0] for call in bus.calls)


@pytest.mark.parametrize("failure", ["owner", "adapter", "dbus"])
async def test_active_monitor_failure_cleans_up(probe, failure):
    backend, bus = probe
    await backend.async_start()
    task = backend._task
    if failure == "owner":
        bus.owner = ":1.99"
    elif failure == "adapter":
        del bus.objects[ADAPTER_PATH]
    else:
        bus.failures["get_objects"] = ProbeError("Disconnected")
    await task
    assert backend.data["state"] == "error"
    assert not bus.exported


async def test_unavailable_inspection_can_retry(probe):
    backend, bus = probe
    bus.failures["connect"] = ProbeError("System D-Bus unavailable")
    await backend.async_inspect()
    assert backend.data["state"] == "adapter_unavailable"
    bus.failures.clear()
    await backend.async_start()
    assert backend.data["state"] == "advertising"


async def test_names_and_empty_timeout_errors_are_redacted(probe):
    backend, bus = probe
    bus.objects[DEVICE_PATH][DEVICE]["Alias"] = "Living room projector"
    bus.failures["register_application"] = ProbeError("Denied Living room projector")
    with pytest.raises(ProbeError):
        await backend.async_start()
    assert "Living room" not in json.dumps(backend.data)
    bus.failures["register_application"] = TimeoutError()
    with pytest.raises(ProbeError, match="TimeoutError"):
        await backend.async_start()


async def test_released_advertisement_is_reflected_in_status(probe):
    backend, bus = probe
    await backend.async_start()
    advertisement = next(
        obj for obj in bus.exported.values() if isinstance(obj, Advertisement)
    )
    advertisement.Release()
    assert backend.data["advertisement_registered"] is False
    assert backend.data["state"] == "checking"


async def test_pairing_window_is_bounded_and_settings_restored(probe):
    backend, bus = probe
    properties = bus.objects[ADAPTER_PATH][ADAPTER]
    properties["PairableTimeout"] = 90
    await backend.async_start()
    assert properties["Pairable"] is True
    assert properties["PairableTimeout"] == 120
    assert backend.data["pairing_window_opened"]
    assert backend.data["adapters"][0]["pairable"]
    assert not backend.data["pairing_settings_restored"]
    await backend.async_stop()
    assert properties["Pairable"] is False
    assert properties["PairableTimeout"] == 90
    assert backend.data["pairing_settings_restored"]
    assert not backend.data["cleanup_errors"]


async def test_existing_pairing_window_is_left_under_its_owner(probe):
    backend, bus = probe
    properties = bus.objects[ADAPTER_PATH][ADAPTER]
    properties.update(Pairable=True, PairableTimeout=300)
    await backend.async_start()
    await backend.async_stop()
    assert not any(call[0] == "set_adapter_property" for call in bus.calls)
    assert properties["Pairable"] is True
    assert properties["PairableTimeout"] == 300
    assert backend.data["pairing_settings_restored"] is None


@pytest.mark.parametrize("property_name", ["Pairable", "PairableTimeout"])
async def test_pairing_permission_failure_closes_resources(probe, property_name):
    backend, bus = probe
    bus.failures[property_name] = ProbeError("org.bluez.Error.NotPermitted")
    with pytest.raises(ProbeError, match="NotPermitted"):
        await backend.async_start()
    assert not bus.exported
    assert bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] is False
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 0
    assert backend.data["pairing_settings_restored"]


async def test_missing_timeout_prevents_unbounded_pairing(probe):
    backend, bus = probe
    del bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"]
    with pytest.raises(ProbeError, match="safely bound"):
        await backend.async_start()
    assert not any(call[0] == "set_adapter_property" for call in bus.calls)
    assert not bus.exported


async def test_cancel_after_enabling_pairing_restores_settings(probe):
    backend, bus = probe
    original_set = bus.set_adapter_property
    enabled = asyncio.Event()

    async def set_and_wait(adapter, name, value, **kwargs):
        await original_set(adapter, name, value, **kwargs)
        if name == "Pairable" and value.value:
            enabled.set()
            await asyncio.Event().wait()

    bus.set_adapter_property = set_and_wait
    task = asyncio.create_task(backend.async_start())
    await enabled.wait()
    assert bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] is True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] is False
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 0
    assert backend.data["pairing_settings_restored"]
    assert not bus.exported


async def test_ambiguous_pairing_timeout_still_restores_settings(probe):
    backend, bus = probe
    original_set = bus.set_adapter_property

    async def set_then_timeout(adapter, name, value, **kwargs):
        await original_set(adapter, name, value, **kwargs)
        if name == "Pairable" and value.value:
            raise TimeoutError

    bus.set_adapter_property = set_then_timeout
    with pytest.raises(ProbeError, match="TimeoutError"):
        await backend.async_start()
    assert bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] is False
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 0
    assert backend.data["pairing_settings_restored"]


@pytest.mark.parametrize("changed", ["daemon", "adapter", "policy"])
async def test_cleanup_does_not_change_replacement_adapter_or_policy(probe, changed):
    backend, bus = probe
    await backend.async_start()
    if changed == "daemon":
        bus.owner = ":1.99"
    elif changed == "adapter":
        bus.objects[ADAPTER_PATH][ADAPTER]["Address"] = "00:00:00:00:00:00"
    else:
        bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] = 60
    call_count = len(bus.calls)
    await backend.async_stop()
    assert not any(call[0] == "set_adapter_property" for call in bus.calls[call_count:])
    assert backend.data["cleanup_errors"]
    assert backend.data["pairing_settings_restored"] is False
    assert not bus.exported


async def test_failure_to_close_pairing_keeps_daemon_timeout(probe):
    backend, bus = probe
    await backend.async_start()
    bus.failures["Pairable"] = ProbeError("Cannot close pairing")
    await backend.async_stop()
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 120
    assert not backend.data["pairing_settings_restored"]
    assert "Cannot close" in backend.data["cleanup_errors"][0]


async def test_pairing_close_must_be_confirmed_before_unlimited_timeout(probe):
    backend, bus = probe
    await backend.async_start()
    original_set = bus.set_adapter_property

    async def ignore_close(adapter, name, value, **kwargs):
        if name == "Pairable" and not value.value:
            return
        await original_set(adapter, name, value, **kwargs)

    bus.set_adapter_property = ignore_close
    await backend.async_stop()
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 120
    assert not backend.data["pairing_settings_restored"]
    assert "finite timeout" in backend.data["cleanup_errors"][0]


async def test_daemon_timeout_expiry_can_be_restored(probe):
    backend, bus = probe
    await backend.async_start()
    bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] = False
    await backend.async_stop()
    assert backend.data["pairing_settings_restored"]
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 0


async def test_pairing_milestones_survive_disconnect_and_stop(probe):
    backend, bus = probe
    await backend.async_start()
    bus.objects[DEVICE_PATH][DEVICE].update(Connected=True, Paired=True, Bonded=True)
    backend._objects = await bus.get_objects()
    backend._observe_connection()
    backend._application.keyboard.ReadValue({"device": Variant("o", DEVICE_PATH)})
    backend._application.keyboard.StartNotify()
    backend._application.consumer.StartNotify()
    await backend.async_stop()
    assert not backend.data["hid_ready"]
    assert set(backend.data["checks_observed"]) >= {
        "projector_paired",
        "projector_bond",
        "target_gatt_access",
        "keyboard_subscription",
        "consumer_subscription",
        "hid_subscriptions_with_exclusive_target_connection",
    }


async def test_daemon_restart_between_restore_check_and_write(probe):
    backend, bus = probe
    await backend.async_start()
    original_get = bus.get_objects

    async def restart_after_read():
        snapshot = await original_get()
        bus.owner = ":1.99"
        bus.objects[ADAPTER_PATH][ADAPTER].update(Pairable=True, PairableTimeout=300)
        return snapshot

    bus.get_objects = restart_after_read
    await backend.async_stop()
    assert bus.objects[ADAPTER_PATH][ADAPTER]["PairableTimeout"] == 300
    assert bus.objects[ADAPTER_PATH][ADAPTER]["Pairable"] is True
    assert not backend.data["pairing_settings_restored"]
    assert "owner changed" in backend.data["cleanup_errors"][0]


async def test_active_adapter_renumbering_ends_test_without_modifying_replacement(
    probe,
):
    backend, bus = probe
    await backend.async_start()
    bus.objects["/org/bluez/hci3"] = bus.objects.pop(ADAPTER_PATH)
    with pytest.raises(ProbeError, match="Adapter changed during"):
        await backend._read_adapter()
    await backend.async_stop()
    assert bus.objects["/org/bluez/hci3"][ADAPTER]["PairableTimeout"] == 120
    assert not backend.data["pairing_settings_restored"]
