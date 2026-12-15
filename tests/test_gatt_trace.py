"""Protocol evidence and real dbus-fast notification encoding."""

import json

import pytest
from dbus_fast import DBusError, Variant
from dbus_fast.message_bus import BaseMessageBus

from custom_components.xgimi_titan_pjlink.bluetooth.gatt import (
    GattApplication,
    ReportReference,
)
from custom_components.xgimi_titan_pjlink.bluetooth.probe import BluetoothProbe
from custom_components.xgimi_titan_pjlink.bluetooth.profile import PNP_ID, uuid16

from .fake_bluez import DEVICE_PATH, PROJECTOR, FakeBlueZ


@pytest.fixture
async def tracing():
    bus = FakeBlueZ()
    probe = BluetoothProbe("trace", PROJECTOR, "hci0", bus_factory=lambda: bus)
    await probe.async_start()
    yield probe, probe._application
    await probe.async_stop()


def _characteristic(app, uuid):
    return next(obj for obj in app.objects if obj.UUID == uuid16(uuid))


@pytest.mark.parametrize("link", ["LE", "BR/EDR"])
async def test_trace_records_actual_transport_and_public_metadata(tracing, link):
    probe, app = tracing
    options = {"device": Variant("o", DEVICE_PATH), "link": Variant("s", link)}
    pnp = _characteristic(app, 0x2A50)
    assert pnp.ReadValue.__wrapped__(pnp, options) == PNP_ID
    ref = next(obj for obj in app.objects if isinstance(obj, ReportReference))
    ref.ReadValue(options)
    assert probe.data["att_links_observed"] == [link]
    records = probe.data["gatt_operations"]
    assert records[0]["metadata_hex"] == PNP_ID.hex()
    assert records[1]["metadata_hex"] == "0101"
    assert all(record["target"] and record["link"] == link for record in records)
    assert PROJECTOR not in json.dumps(records)


async def test_trace_records_rejected_protocol_mode_without_silently_accepting_it(
    tracing,
):
    probe, app = tracing
    options = {"device": Variant("o", DEVICE_PATH), "link": Variant("s", "LE")}
    mode = _characteristic(app, 0x2A4E)
    with pytest.raises(DBusError):
        mode.WriteValue(b"\x00", options)
    record = probe.data["gatt_operations"][-1]
    assert record["operation"] == "WriteValue"
    assert record["mode_hex"] == "00"
    assert record["result"] == "org.bluez.Error.NotSupported"
    mode.WriteValue(b"\x01", options)
    assert probe.data["gatt_operations"][-1]["result"] == "accepted"


async def test_trace_redacts_foreign_peers_and_arbitrary_writes(tracing):
    probe, app = tracing
    options = {
        "device": Variant("o", DEVICE_PATH + "_FOREIGN"),
        "link": Variant("s", "BR/EDR"),
    }
    pnp = _characteristic(app, 0x2A50)
    with pytest.raises(DBusError):
        pnp.ReadValue(options)
    assert not probe.data["gatt_operations"][-1]["target"]
    assert probe.data["att_links_observed"] == []
    options["device"] = Variant("o", DEVICE_PATH)
    secret = b"private arbitrary write 123456"
    with pytest.raises(DBusError):
        app.keyboard.WriteValue(secret, options)
    text = json.dumps(probe.data)
    assert "123456" not in text and secret.hex() not in text
    assert PROJECTOR not in text and "FOREIGN" not in text
    assert "metadata_hex" not in probe.data["gatt_operations"][-1]


async def test_trace_handles_read_offsets_and_errors(tracing):
    probe, app = tracing
    pnp = _characteristic(app, 0x2A50)
    options = {"device": Variant("o", DEVICE_PATH), "offset": Variant("q", 2)}
    pnp.ReadValue(options)
    assert probe.data["gatt_operations"][-1]["offset"] == 2
    assert probe.data["gatt_operations"][-1]["length"] == 5
    options["offset"] = Variant("q", 99)
    with pytest.raises(DBusError):
        pnp.ReadValue(options)
    assert (
        probe.data["gatt_operations"][-1]["result"] == "org.bluez.Error.InvalidOffset"
    )
    assert probe.data["gatt_operations"][-1]["length"] is None


async def test_trace_is_bounded_and_unknown_link_is_not_copied(tracing):
    probe, app = tracing
    options = {"device": Variant("o", DEVICE_PATH), "link": Variant("s", PROJECTOR)}
    for _ in range(70):
        app.keyboard.ReadValue(options)
    assert len(probe.data["gatt_operations"]) == 64
    assert probe.data["gatt_operations_dropped"] == 6
    assert probe.data["att_links_observed"] == ["unknown"]
    assert PROJECTOR not in json.dumps(probe.data)


async def test_trace_does_not_copy_malformed_offset(tracing):
    probe, _ = tracing
    probe._gatt_trace(
        "ReadValue",
        uuid16(0x2A50),
        {"offset": Variant("s", PROJECTOR)},
        None,
        "org.bluez.Error.InvalidArguments",
    )
    assert probe.data["gatt_operations"][-1]["offset"] is None
    assert PROJECTOR not in json.dumps(probe.data)


def test_real_dbus_fast_emitter_builds_value_signals_at_keyboard_path():
    class CaptureBus(BaseMessageBus):
        def _setup_socket(self):
            pass

        def send(self, message):
            self.messages.append(message)

    bus = CaptureBus(bus_address="unix:path=/tmp/no-server-needed")
    bus.messages = []
    app = GattApplication("/test", lambda _: None, lambda: None)
    for obj in [app, *app.objects]:
        bus.export(obj.path, obj)
    bus.messages.clear()
    app.keyboard.StartNotify()
    down = bytes.fromhex("0000510000000000")
    app.keyboard.notify_input(down)
    app.keyboard.notify_input(bytes(8))
    signals = [m for m in bus.messages if "Value" in m.body[1]]
    assert len(signals) == 2
    assert [m.body[1]["Value"].value for m in signals] == [down, bytes(8)]
    for message in signals:
        assert message.path == app.keyboard.path
        assert message.interface == "org.freedesktop.DBus.Properties"
        assert message.body[0] == "org.bluez.GattCharacteristic1"
        assert message.body[1]["Value"].signature == "ay"
        assert message._marshall(False)
    for obj in [app, *app.objects]:
        bus.unexport(obj.path)
