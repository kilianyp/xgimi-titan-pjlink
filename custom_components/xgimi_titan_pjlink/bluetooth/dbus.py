"""Bounded calls to the existing system BlueZ service."""

import asyncio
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
    ) -> list:
        if self._bus is None:
            raise ProbeError("System D-Bus is not connected")
        async with asyncio.timeout(5):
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
        if reply is None:
            raise ProbeError("BlueZ did not reply")
        if reply.message_type == MessageType.ERROR:
            raise ProbeError(f"{reply.error_name}: {reply.body}")
        return reply.body

    async def get_objects(self) -> dict:
        return unpack((await self._call("/", OBJECT_MANAGER, "GetManagedObjects"))[0])

    async def get_owner(self) -> str:
        assert self._bus is not None
        async with asyncio.timeout(5):
            reply = await self._bus.call(
                Message(
                    destination="org.freedesktop.DBus",
                    path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus",
                    member="GetNameOwner",
                    signature="s",
                    body=["org.bluez"],
                )
            )
        if reply is None or reply.message_type == MessageType.ERROR:
            raise ProbeError("BlueZ service is unavailable")
        return reply.body[0]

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

    def disconnect(self) -> None:
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None
