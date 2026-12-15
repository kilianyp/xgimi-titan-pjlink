"""Bounded calls to the existing system BlueZ service."""

import asyncio
from collections.abc import Callable
from typing import Any

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface

OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
GATT_MANAGER = "org.bluez.GattManager1"
ADVERTISING_MANAGER = "org.bluez.LEAdvertisingManager1"


class ProbeError(Exception):
    """The requested Bluetooth feasibility operation could not complete."""

    def __init__(
        self,
        message: str,
        *,
        error_name: str | None = None,
        operation: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_name = error_name
        self.operation = operation


def unpack(value: Any) -> Any:
    """Convert D-Bus variants into ordinary values."""
    if isinstance(value, Variant):
        return unpack(value.value)
    if isinstance(value, dict):
        return {key: unpack(item) for key, item in value.items()}
    if isinstance(value, list):
        return [unpack(item) for item in value]
    return value


class BlueZBus:
    """Own one D-Bus connection and only the objects registered through it."""

    def __init__(self) -> None:
        self._bus: MessageBus | None = None

    async def connect(self) -> None:
        if self._bus is None or not self._bus.connected:
            async with asyncio.timeout(5):
                self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()

    async def _call(
        self,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        body=None,
        *,
        destination: str = "org.bluez",
        call_timeout: float = 5,
    ) -> list:
        if self._bus is None:
            raise ProbeError("System D-Bus is not connected")
        try:
            async with asyncio.timeout(call_timeout):
                reply = await self._bus.call(
                    Message(
                        destination=destination,
                        path=path,
                        interface=interface,
                        member=member,
                        signature=signature,
                        body=body or [],
                    )
                )
        except TimeoutError as error:
            raise ProbeError(
                f"D-Bus {member} timed out",
                error_name="org.freedesktop.DBus.Error.Timeout",
                operation=member,
            ) from error
        if reply is None:
            raise ProbeError(
                "BlueZ did not reply",
                error_name="org.freedesktop.DBus.Error.NoReply",
                operation=member,
            )
        if reply.message_type == MessageType.ERROR:
            raise ProbeError(
                f"{reply.error_name}: {reply.body}",
                error_name=reply.error_name,
                operation=member,
            )
        return reply.body

    async def get_objects(self) -> dict:
        return unpack((await self._call("/", OBJECT_MANAGER, "GetManagedObjects"))[0])

    async def get_owner(self) -> str:
        return (
            await self._call(
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetNameOwner",
                "s",
                ["org.bluez"],
                destination="org.freedesktop.DBus",
            )
        )[0]

    def export(self, path: str, interface: ServiceInterface) -> None:
        assert self._bus is not None
        self._bus.export(path, interface)

    def unexport(self, path: str) -> None:
        if self._bus is not None:
            self._bus.unexport(path)

    async def register_application(self, adapter: str, path: str) -> None:
        await self._call(
            adapter, GATT_MANAGER, "RegisterApplication", "oa{sv}", [path, {}]
        )

    async def unregister_application(self, adapter: str, path: str) -> None:
        await self._call(adapter, GATT_MANAGER, "UnregisterApplication", "o", [path])

    async def register_advertisement(self, adapter: str, path: str) -> None:
        await self._call(
            adapter, ADVERTISING_MANAGER, "RegisterAdvertisement", "oa{sv}", [path, {}]
        )

    async def unregister_advertisement(self, adapter: str, path: str) -> None:
        await self._call(
            adapter, ADVERTISING_MANAGER, "UnregisterAdvertisement", "o", [path]
        )

    async def set_adapter_property(
        self, adapter: str, name: str, value: Variant, *, owner: str
    ) -> None:
        await self._call(
            adapter,
            "org.freedesktop.DBus.Properties",
            "Set",
            "ssv",
            [ADAPTER, name, value],
            destination=owner,
        )

    async def register_agent(self, path: str, *, owner: str) -> None:
        assert self._bus is not None

        def guard(message):
            if (
                message.message_type == MessageType.METHOD_CALL
                and message.path == path
                and message.interface in (None, "org.bluez.Agent1")
                and message.sender != owner
            ):
                return Message.new_error(
                    message,
                    "org.freedesktop.DBus.Error.AccessDenied",
                    "Only BlueZ may call the test agent",
                )
            return None

        self._bus.add_message_handler(guard)
        await self._call(
            "/org/bluez",
            "org.bluez.AgentManager1",
            "RegisterAgent",
            "os",
            [path, "NoInputNoOutput"],
            destination=owner,
        )

    async def unregister_agent(self, path: str, *, owner: str) -> None:
        await self._call(
            "/org/bluez",
            "org.bluez.AgentManager1",
            "UnregisterAgent",
            "o",
            [path],
            destination=owner,
        )

    async def pair(self, path: str, *, owner: str, wait_seconds: float) -> None:
        await self._call(
            path, DEVICE, "Pair", destination=owner, call_timeout=wait_seconds
        )

    async def watch_devices(
        self, adapter: str, owner: str, changed: Callable
    ) -> Callable:
        """Observe short connections without polling; only accept BlueZ signals."""
        assert self._bus is not None

        def handler(message):
            if message.message_type != MessageType.SIGNAL or message.sender != owner:
                return
            if (
                message.interface == "org.freedesktop.DBus.Properties"
                and message.member == "PropertiesChanged"
                and message.body[0] == DEVICE
            ):
                path, properties = message.path, unpack(message.body[1])
                for key in message.body[2]:
                    properties[key] = None
            elif (
                message.interface == OBJECT_MANAGER
                and message.member == "InterfacesAdded"
                and DEVICE in message.body[1]
            ):
                path, properties = message.body[0], unpack(message.body[1][DEVICE])
            elif (
                message.interface == OBJECT_MANAGER
                and message.member == "InterfacesRemoved"
                and DEVICE in message.body[1]
            ):
                path, properties = message.body[0], None
            else:
                return
            if path and path.startswith(adapter + "/dev_"):
                changed(path, properties)

        self._bus.add_message_handler(handler)
        try:
            for interface, member in [
                ("org.freedesktop.DBus.Properties", "PropertiesChanged"),
                (OBJECT_MANAGER, "InterfacesAdded"),
                (OBJECT_MANAGER, "InterfacesRemoved"),
            ]:
                rule = (
                    f"type='signal',sender='{owner}',"
                    f"interface='{interface}',member='{member}'"
                )
                await self._call(
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "AddMatch",
                    "s",
                    [rule],
                    destination="org.freedesktop.DBus",
                )
        except BaseException:
            self._bus.remove_message_handler(handler)
            raise
        return lambda: self._bus.remove_message_handler(handler)

    def disconnect(self) -> None:
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None
