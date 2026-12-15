"""A minimal HID-over-GATT server for observing pairing and subscriptions.

The BlueZ daemon owns CCCDs, encryption and bonding. The runtime guards manual
input notifications against the active window and configured projector state.
"""

from collections.abc import Callable
from typing import Annotated

from dbus_fast import DBusError, PropertyAccess, Variant
from dbus_fast.annotations import DBusSignature
from dbus_fast.service import ServiceInterface, dbus_method, dbus_property

from .dbus import OBJECT_MANAGER
from .profile import HID_REPORT_MAP, LOCAL_NAME, PNP_ID, uuid16

DBusString = Annotated[str, DBusSignature("s")]
DBusPath = Annotated[str, DBusSignature("o")]
DBusBool = Annotated[bool, DBusSignature("b")]
DBusBytes = Annotated[bytes, DBusSignature("ay")]
DBusStrings = Annotated[list[str], DBusSignature("as")]
DBusUint16 = Annotated[int, DBusSignature("q")]
DBusOptions = Annotated[dict[str, Variant], DBusSignature("a{sv}")]
DBusObjects = Annotated[dict, DBusSignature("a{oa{sa{sv}}}")]

SERVICE = "org.bluez.GattService1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
DESCRIPTOR = "org.bluez.GattDescriptor1"


class GattService(ServiceInterface):
    def __init__(self, path: str, uuid: int) -> None:
        super().__init__(SERVICE)
        self.path = path
        self.uuid = uuid16(uuid)

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> DBusString:
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> DBusBool:
        return True

    def properties(self) -> dict:
        return {"UUID": Variant("s", self.uuid), "Primary": Variant("b", True)}


class GattCharacteristic(ServiceInterface):
    def __init__(
        self,
        path: str,
        service: str,
        uuid: int,
        value: bytes,
        flags: list[str],
        authorize: Callable,
        changed: Callable,
        trace: Callable = lambda *_: None,
    ) -> None:
        super().__init__(CHARACTERISTIC)
        self.path, self.service, self.uuid = path, service, uuid16(uuid)
        self.value, self.flags = value, flags
        self._authorize, self._changed = authorize, changed
        self._trace = trace
        self.notifying = False

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> DBusString:
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> DBusPath:
        return self.service

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> DBusStrings:
        return self.flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> DBusBytes:
        return self.value

    @dbus_property(access=PropertyAccess.READ)
    def Notifying(self) -> DBusBool:
        return self.notifying

    @dbus_method()
    def ReadValue(self, options: DBusOptions) -> DBusBytes:
        try:
            self._authorize(options)
            offset = options.get("offset", Variant("q", 0)).value
            if offset > len(self.value):
                raise DBusError("org.bluez.Error.InvalidOffset", "Invalid read offset")
            value = self.value[offset:]
        except DBusError as error:
            self._trace("ReadValue", self.uuid, options, None, error.type)
            raise
        self._trace("ReadValue", self.uuid, options, value, None)
        return value

    @dbus_method()
    def WriteValue(self, value: DBusBytes, options: DBusOptions):
        try:
            self._authorize(options)
            if not (
                (self.uuid == uuid16(0x2A4C) and value in (b"\x00", b"\x01"))
                or (self.uuid == uuid16(0x2A4E) and value == b"\x01")
            ):
                raise DBusError("org.bluez.Error.NotSupported", "Unsupported write")
        except DBusError as error:
            self._trace("WriteValue", self.uuid, options, value, error.type)
            raise
        self._trace("WriteValue", self.uuid, options, value, None)

    @dbus_method()
    def StartNotify(self):
        if "notify" not in self.flags:
            raise DBusError("org.bluez.Error.NotSupported", "Not a report")
        self.notifying = True
        self.emit_properties_changed({"Notifying": True})
        self._changed()

    @dbus_method()
    def StopNotify(self):
        self.notifying = False
        self.emit_properties_changed({"Notifying": False})
        self._changed()

    def notify_input(self, value: bytes) -> None:
        """Queue an input report; caller verifies the intended connected peer."""
        if (
            self.uuid != uuid16(0x2A4D)
            or not self.notifying
            or len(value) != len(self.value)
        ):
            raise DBusError("org.bluez.Error.NotPermitted", "Input report is not ready")
        self.value = value
        self.emit_properties_changed({"Value": value})

    def properties(self) -> dict:
        return {
            "UUID": Variant("s", self.uuid),
            "Service": Variant("o", self.service),
            "Flags": Variant("as", self.flags),
            "Value": Variant("ay", self.value),
            "Notifying": Variant("b", self.notifying),
        }


class ReportReference(ServiceInterface):
    def __init__(self, characteristic: GattCharacteristic, report_id: int) -> None:
        super().__init__(DESCRIPTOR)
        self.characteristic = characteristic
        self.path = characteristic.path + "/reference"
        self.value = bytes((report_id, 1))

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> DBusString:
        return uuid16(0x2908)

    @dbus_property(access=PropertyAccess.READ)
    def Characteristic(self) -> DBusPath:
        return self.characteristic.path

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> DBusStrings:
        return ["read", "encrypt-read"]

    @dbus_method()
    def ReadValue(self, options: DBusOptions) -> DBusBytes:
        try:
            self.characteristic._authorize(options)
            offset = options.get("offset", Variant("q", 0)).value
            if offset > len(self.value):
                raise DBusError("org.bluez.Error.InvalidOffset", "Invalid read offset")
            value = self.value[offset:]
        except DBusError as error:
            self.characteristic._trace(
                "ReadValue", uuid16(0x2908), options, None, error.type
            )
            raise
        self.characteristic._trace("ReadValue", uuid16(0x2908), options, value, None)
        return value

    def properties(self) -> dict:
        return {
            "UUID": Variant("s", uuid16(0x2908)),
            "Characteristic": Variant("o", self.characteristic.path),
            "Flags": Variant("as", self.Flags),
        }


class GattApplication(ServiceInterface):
    def __init__(
        self,
        path: str,
        authorize: Callable,
        changed: Callable,
        trace: Callable = lambda *_: None,
    ) -> None:
        super().__init__(OBJECT_MANAGER)
        self.path = path
        self.objects: list[ServiceInterface] = []
        for service_index, (service_uuid, definitions) in enumerate(
            [
                (
                    0x1812,
                    [
                        (0x2A4A, b"\x11\x01\x00\x02", ["read", "encrypt-read"]),
                        (0x2A4B, HID_REPORT_MAP, ["read", "encrypt-read"]),
                        (0x2A4C, b"\x00", ["write-without-response", "encrypt-write"]),
                        (
                            0x2A4E,
                            b"\x01",
                            [
                                "read",
                                "write-without-response",
                                "encrypt-read",
                                "encrypt-write",
                            ],
                        ),
                        (
                            0x2A4D,
                            bytes(8),
                            ["read", "notify", "encrypt-read", "encrypt-notify"],
                        ),
                        (
                            0x2A4D,
                            bytes(6),
                            ["read", "notify", "encrypt-read", "encrypt-notify"],
                        ),
                    ],
                ),
                (
                    0x180A,
                    [
                        (0x2A29, b"Seneasy", ["read"]),
                        (0x2A50, PNP_ID, ["read"]),
                    ],
                ),
                (0x180F, [(0x2A19, bytes((100,)), ["read"])]),
            ]
        ):
            service = GattService(f"{path}/service{service_index}", service_uuid)
            self.objects.append(service)
            for index, (uuid, value, flags) in enumerate(definitions):
                characteristic = GattCharacteristic(
                    f"{service.path}/char{index}",
                    service.path,
                    uuid,
                    value,
                    flags,
                    authorize,
                    changed,
                    trace,
                )
                self.objects.append(characteristic)
                if uuid == 0x2A4D:
                    report_id = 1 if len(value) == 8 else 2
                    self.objects.append(ReportReference(characteristic, report_id))
                    if report_id == 1:
                        self.keyboard = characteristic
                    else:
                        self.consumer = characteristic

    @dbus_method()
    def GetManagedObjects(self) -> DBusObjects:
        return {obj.path: {obj.name: obj.properties()} for obj in self.objects}


class Advertisement(ServiceInterface):
    def __init__(self, path: str, seconds: int, released: Callable) -> None:
        super().__init__("org.bluez.LEAdvertisement1")
        self.path, self.seconds, self._released = path, seconds, released

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> DBusString:
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> DBusStrings:
        return [uuid16(0x1812)]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> DBusString:
        return LOCAL_NAME

    @dbus_property(access=PropertyAccess.READ)
    def Appearance(self) -> DBusUint16:
        return 0x0180

    @dbus_property(access=PropertyAccess.READ)
    def Discoverable(self) -> DBusBool:
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Timeout(self) -> DBusUint16:
        return self.seconds

    @dbus_method()
    def Release(self):
        self._released()
