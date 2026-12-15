"""Check D-Bus messages and failures without a system bus."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dbus_fast import Message, MessageType, Variant
from dbus_fast.service import ServiceInterface

from custom_components.xgimi_titan_pjlink.bluetooth.dbus import (
    ADVERTISING_MANAGER,
    GATT_MANAGER,
    BlueZBus,
    ProbeError,
)
from custom_components.xgimi_titan_pjlink.bluetooth.gatt import (
    Advertisement,
    GattApplication,
)

from .fake_bluez import ADAPTER_PATH


@pytest.fixture
def bus():
    backend = BlueZBus()
    connection = MagicMock()
    connection.connected = True
    connection.call = AsyncMock(
        return_value=Message(message_type=MessageType.METHOD_RETURN, reply_serial=1)
    )
    backend._bus = connection
    return backend, connection


async def test_connect_export_and_disconnect(bus):
    backend, connection = bus
    await backend.connect()
    app = GattApplication("/test", lambda _: None, lambda: None)
    backend.export(app.path, app)
    backend.unexport(app.path)
    connection.export.assert_called_once_with(app.path, app)
    connection.unexport.assert_called_once_with(app.path)
    backend.disconnect()
    connection.disconnect.assert_called_once()
    assert backend._bus is None
    factory = MagicMock()
    factory.connect = AsyncMock(return_value=connection)
    with patch(
        "custom_components.xgimi_titan_pjlink.bluetooth.dbus.MessageBus",
        return_value=factory,
    ):
        await backend.connect()
    assert backend._bus is connection


@pytest.mark.parametrize(
    ("method", "interface", "member", "signature"),
    [
        ("register_application", GATT_MANAGER, "RegisterApplication", "oa{sv}"),
        ("unregister_application", GATT_MANAGER, "UnregisterApplication", "o"),
        (
            "register_advertisement",
            ADVERTISING_MANAGER,
            "RegisterAdvertisement",
            "oa{sv}",
        ),
        (
            "unregister_advertisement",
            ADVERTISING_MANAGER,
            "UnregisterAdvertisement",
            "o",
        ),
    ],
)
async def test_registration_messages(bus, method, interface, member, signature):
    backend, connection = bus
    await getattr(backend, method)(ADAPTER_PATH, "/test")
    message = connection.call.call_args.args[0]
    assert message.destination == "org.bluez"
    assert message.path == ADAPTER_PATH
    assert message.interface == interface
    assert message.member == member
    assert message.signature == signature
    assert message.body[0] == "/test"
    assert message._marshall(False)  # Check the real library's wire encoding.


async def test_read_objects_and_owner(bus):
    backend, connection = bus
    objects = {ADAPTER_PATH: {"org.bluez.Adapter1": {"Powered": Variant("b", True)}}}
    connection.call.return_value = Message(
        message_type=MessageType.METHOD_RETURN,
        reply_serial=1,
        signature="a{oa{sa{sv}}}",
        body=[objects],
    )
    assert (await backend.get_objects())[ADAPTER_PATH]["org.bluez.Adapter1"][
        "Powered"
    ] is True
    connection.call.return_value = Message(
        message_type=MessageType.METHOD_RETURN,
        reply_serial=1,
        signature="s",
        body=[":1.42"],
    )
    assert await backend.get_owner() == ":1.42"
    message = connection.call.call_args.args[0]
    assert message.destination == "org.freedesktop.DBus"
    assert message.member == "GetNameOwner"
    assert message.body == ["org.bluez"]


@pytest.mark.parametrize("method", ["get_objects", "get_owner"])
@pytest.mark.parametrize("failure", ["empty", "error", "timeout"])
async def test_bus_errors(bus, method, failure):
    backend, connection = bus
    if failure == "empty":
        connection.call.return_value = None
    elif failure == "error":
        connection.call.return_value = Message(
            message_type=MessageType.ERROR,
            reply_serial=1,
            error_name="org.bluez.Error.NotPermitted",
            signature="s",
            body=["Denied"],
        )
    else:
        connection.call.side_effect = TimeoutError
    with pytest.raises((ProbeError, TimeoutError)):
        await getattr(backend, method)()


async def test_call_requires_connection():
    with pytest.raises(ProbeError, match="not connected"):
        await BlueZBus().get_objects()


def test_exported_properties_encode_on_the_wire():
    app = GattApplication("/test/probe", lambda _: None, lambda: None)
    ad = Advertisement("/test/advertisement", 120, lambda: None)
    objects = {}

    def collect(interface, values, path, error):
        assert error is None
        objects[path] = {interface.name: values}

    # dbus-fast's ObjectManager uses these decorated properties, rather than
    # the application's helper method, to build its actual GetManagedObjects reply.
    for obj in [*app.objects, ad]:
        ServiceInterface._get_all_property_values(obj, collect, obj.path)
    message = Message(
        message_type=MessageType.METHOD_RETURN,
        reply_serial=1,
        signature="a{oa{sa{sv}}}",
        body=[objects],
    )
    assert message._marshall(False)
    assert objects[ad.path][ad.name]["Timeout"].value == 120
    assert not ad.path.startswith(app.path + "/")


@pytest.mark.parametrize(
    ("name", "value"),
    [("Pairable", Variant("b", True)), ("PairableTimeout", Variant("u", 120))],
)
async def test_pairing_property_messages(bus, name, value):
    backend, connection = bus
    await backend.set_adapter_property(ADAPTER_PATH, name, value, owner=":1.42")
    message = connection.call.call_args.args[0]
    assert message.destination == ":1.42"
    assert message.interface == "org.freedesktop.DBus.Properties"
    assert message.member == "Set"
    assert message.path == ADAPTER_PATH
    assert message.signature == "ssv"
    assert message.body[0:2] == ["org.bluez.Adapter1", name]
    assert message.body[2].value == value.value
    assert message._marshall(False)
