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


@pytest.mark.parametrize("interface", ["org.bluez.Agent1", None])
async def test_agent_registration_pair_and_sender_guard(bus, interface):
    backend, connection = bus
    await backend.register_agent("/test/agent", owner=":1.42")
    message = connection.call.call_args.args[0]
    assert message.destination == ":1.42"
    assert message.member == "RegisterAgent"
    assert message.body == ["/test/agent", "NoInputNoOutput"]
    assert message._marshall(False)
    guard = connection.add_message_handler.call_args.args[0]
    request = Message(
        path="/test/agent",
        interface=interface,
        member="RequestAuthorization",
        signature="o",
        body=["/test/device"],
        sender=":1.99",
        serial=1,
    )
    assert guard(request).error_name == "org.freedesktop.DBus.Error.AccessDenied"
    request.sender = ":1.42"
    assert guard(request) is None
    await backend.pair("/test/device", owner=":1.42", wait_seconds=0.1)
    message = connection.call.call_args.args[0]
    assert message.member == "Pair" and message.destination == ":1.42"
    assert message.path == "/test/device" and message.interface == "org.bluez.Device1"
    assert message._marshall(False)
    await backend.unregister_agent("/test/agent", owner=":1.42")
    assert connection.call.call_args.args[0].member == "UnregisterAgent"
    assert all(
        call.args[0].member != "RequestDefaultAgent"
        for call in connection.call.call_args_list
    )


async def test_signal_watch_filters_sender_path_and_invalidated_properties(bus):
    from custom_components.xgimi_titan_pjlink.bluetooth.dbus import (
        DEVICE,
        OBJECT_MANAGER,
    )

    from .fake_bluez import DEVICE_PATH

    backend, connection = bus
    changed = MagicMock()
    unwatch = await backend.watch_devices(ADAPTER_PATH, ":1.42", changed)
    assert connection.call.call_count == 3
    assert all(
        call.args[0].member == "AddMatch" for call in connection.call.call_args_list
    )
    handler = connection.add_message_handler.call_args.args[0]
    props = Message(
        message_type=MessageType.SIGNAL,
        path=DEVICE_PATH,
        interface="org.freedesktop.DBus.Properties",
        member="PropertiesChanged",
        signature="sa{sv}as",
        body=[DEVICE, {"Connected": Variant("b", True)}, ["Bonded"]],
        sender=":1.99",
    )
    handler(props)
    changed.assert_not_called()
    props.sender = ":1.42"
    handler(props)
    changed.assert_called_with(DEVICE_PATH, {"Connected": True, "Bonded": None})
    handler(
        Message(
            message_type=MessageType.SIGNAL,
            path="/",
            interface=OBJECT_MANAGER,
            member="InterfacesAdded",
            signature="oa{sa{sv}}",
            body=[DEVICE_PATH, {DEVICE: {"Connected": Variant("b", True)}}],
            sender=":1.42",
        )
    )
    changed.assert_called_with(DEVICE_PATH, {"Connected": True})
    handler(
        Message(
            message_type=MessageType.SIGNAL,
            path="/",
            interface=OBJECT_MANAGER,
            member="InterfacesRemoved",
            signature="oas",
            body=[DEVICE_PATH, [DEVICE]],
            sender=":1.42",
        )
    )
    changed.assert_called_with(DEVICE_PATH, None)
    changed.reset_mock()
    props.path = "/org/bluez/hci9/dev_11_22_33_44_55_66"
    handler(props)
    props.path = DEVICE_PATH
    props.body[0] = "org.bluez.Adapter1"
    handler(props)
    changed.assert_not_called()
    unwatch()
    connection.remove_message_handler.assert_called_once_with(handler)


async def test_watch_registration_failure_removes_handler(bus):
    backend, connection = bus
    connection.call.side_effect = TimeoutError
    with pytest.raises(ProbeError):
        await backend.watch_devices(ADAPTER_PATH, ":1.42", MagicMock())
    connection.remove_message_handler.assert_called_once_with(
        connection.add_message_handler.call_args.args[0]
    )


async def test_pair_error_exposes_bluez_name_and_operation(bus):
    backend, connection = bus
    connection.call.return_value = Message(
        message_type=MessageType.ERROR,
        reply_serial=1,
        error_name="org.bluez.Error.AuthenticationRejected",
        signature="s",
        body=["Authentication Rejected"],
    )
    with pytest.raises(ProbeError) as caught:
        await backend.pair("/test/device", owner=":1.42", wait_seconds=1)
    assert caught.value.error_name == "org.bluez.Error.AuthenticationRejected"
    assert caught.value.operation == "Pair"


async def test_pair_rpc_wait_is_bounded_and_identifies_timeout(bus):
    import asyncio

    backend, connection = bus

    async def no_reply(*_):
        await asyncio.Event().wait()

    connection.call.side_effect = no_reply
    with pytest.raises(ProbeError) as caught:
        await backend.pair("/test/device", owner=":1.42", wait_seconds=0.01)
    assert caught.value.error_name == "org.freedesktop.DBus.Error.Timeout"
    assert caught.value.operation == "Pair"
