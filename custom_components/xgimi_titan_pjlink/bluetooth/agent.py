"""A temporary, target-restricted Just Works pairing agent.

Written from the BlueZ Agent1 API. Numeric confirmation and PIN entry require
an interactive flow and are rejected rather than silently confirmed.
"""

from collections.abc import Callable
from typing import Annotated

from dbus_fast import DBusError
from dbus_fast.annotations import DBusSignature
from dbus_fast.service import ServiceInterface, dbus_method

from .profile import uuid16

Path = Annotated[str, DBusSignature("o")]
String = Annotated[str, DBusSignature("s")]
Uint32 = Annotated[int, DBusSignature("u")]
Uint16 = Annotated[int, DBusSignature("q")]


class PairingAgent(ServiceInterface):
    def __init__(self, path: str, allowed: Callable, event: Callable) -> None:
        super().__init__("org.bluez.Agent1")
        self.path, self._allowed, self._event = path, allowed, event

    def _check(
        self,
        device: str,
        method: str,
        *,
        interactive: bool = False,
        service: str | None = None,
    ) -> None:
        result = "accepted"
        if not self._allowed(device):
            result = "rejected_target_or_window"
        elif interactive:
            result = "rejected_interactive_prompt"
        elif service is not None and service.lower() != uuid16(0x1812):
            result = "rejected_service"
        self._event(method, result)
        if result != "accepted":
            raise DBusError("org.bluez.Error.Rejected", result)

    @dbus_method()
    def RequestAuthorization(self, device: Path):
        self._check(device, "RequestAuthorization")

    @dbus_method()
    def AuthorizeService(self, device: Path, uuid: String):
        self._check(device, "AuthorizeService", service=uuid)

    @dbus_method()
    def RequestConfirmation(self, device: Path, passkey: Uint32):
        self._check(device, "RequestConfirmation", interactive=True)

    @dbus_method()
    def RequestPinCode(self, device: Path) -> String:
        self._check(device, "RequestPinCode", interactive=True)

    @dbus_method()
    def RequestPasskey(self, device: Path) -> Uint32:
        self._check(device, "RequestPasskey", interactive=True)

    @dbus_method()
    def DisplayPinCode(self, device: Path, pincode: String):
        self._check(device, "DisplayPinCode", interactive=True)

    @dbus_method()
    def DisplayPasskey(self, device: Path, passkey: Uint32, entered: Uint16):
        self._check(device, "DisplayPasskey", interactive=True)

    @dbus_method()
    def Cancel(self):
        self._event("Cancel", "cancelled")

    @dbus_method()
    def Release(self):
        self._event("Release", "released")
