"""User-started, time-limited BlueZ peripheral feasibility experiment."""

import asyncio
from collections.abc import Callable
from copy import deepcopy
from time import monotonic

from dbus_fast import DBusError, Variant

from ..const import BLUETOOTH_TEST_SECONDS
from .dbus import (
    ADAPTER,
    ADVERTISING_MANAGER,
    DEVICE,
    GATT_MANAGER,
    BlueZBus,
    ProbeError,
)
from .gatt import Advertisement, GattApplication
from .profile import normalize_address, redact_error

_ACTIVE_ADAPTERS: dict[str, BluetoothProbe] = {}


class BluetoothProbe:
    """Observe GATT/HID feasibility without transmitting keys or wake packets.

    A bounded adapter pairing window uses the existing BlueZ agent. Discovery,
    default agents, trust and bonds are left under the existing system policy.
    """

    def __init__(
        self,
        entry_id: str,
        projector: str,
        adapter: str,
        *,
        adapter_address: str | None = None,
        changed: Callable = lambda: None,
        bus_factory: Callable | None = None,
        seconds: int = BLUETOOTH_TEST_SECONDS,
    ) -> None:
        self.projector = normalize_address(projector)
        self.adapter = adapter
        self.adapter_address = adapter_address
        self._changed, self._bus_factory = changed, bus_factory or BlueZBus
        self._seconds = seconds
        self._path = f"/org/homeassistant/xgimi_titan/{entry_id}/probe"
        self._advertisement_path = (
            f"/org/homeassistant/xgimi_titan/{entry_id}/advertisement"
        )
        self._adapter_path = ""
        self._bus: BlueZBus | None = None
        self._application: GattApplication | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._exported: list[str] = []
        self._gatt_attempted = self._advertising_attempted = False
        self._owner: str | None = None
        self._original_pairable_timeout: int | None = None
        self._pairable_attempted = False
        self._lease: str | None = None
        self._objects: dict = {}
        self._data = self._initial_data()

    @staticmethod
    def _initial_data() -> dict:
        return {
            "state": "idle",
            "gatt_registered": False,
            "advertisement_registered": False,
            "projector_connected": False,
            "projector_paired": False,
            "projector_bonded": False,
            "keyboard_subscribed": False,
            "consumer_subscribed": False,
            "target_read_observed": False,
            "hid_ready": False,
            "other_connected_devices": 0,
            "adapters": [],
            "checks_observed": [],
            "last_error": None,
            "cleanup_errors": [],
            "pairing_policy": "existing_bluez_agent_only",
            "pairing_window_opened": False,
            "pairing_settings_restored": None,
            "power_commands_available": False,
            "bluez_version": None,
            "bluez_version_note": "Not exposed by the inspected D-Bus interfaces",
        }

    @property
    def data(self) -> dict:
        """Return diagnostics with no Bluetooth addresses or device names."""
        return deepcopy(self._data)

    def _publish(self) -> None:
        self._changed()

    def _observe_check(self, name: str) -> None:
        if name not in self._data["checks_observed"]:
            self._data["checks_observed"].append(name)

    def _error_text(self, error: Exception) -> str:
        value = redact_error(str(error)) or type(error).__name__
        for interfaces in self._objects.values():
            for key in ("Name", "Alias"):
                name = interfaces.get(DEVICE, {}).get(key)
                if name:
                    value = value.replace(name, "**REDACTED**")
        return value

    async def _read_adapter(self) -> None:
        if self._bus is None:
            self._bus = self._bus_factory()
        await self._bus.connect()
        self._objects = await self._bus.get_objects()
        adapters = [
            (path, value) for path, value in self._objects.items() if ADAPTER in value
        ]
        self._data["adapters"] = [
            {
                "adapter": path.rsplit("/", 1)[-1],
                "powered": value[ADAPTER].get("Powered", False),
                "pairable": value[ADAPTER].get("Pairable", False),
                "pairable_timeout": value[ADAPTER].get("PairableTimeout"),
                "discovering": value[ADAPTER].get("Discovering", False),
                "roles": value[ADAPTER].get("Roles", []),
                "modalias": value[ADAPTER].get("Modalias"),
                "gatt_manager": GATT_MANAGER in value,
                "advertising_manager": ADVERTISING_MANAGER in value,
                "active_instances": value.get(ADVERTISING_MANAGER, {}).get(
                    "ActiveInstances"
                ),
                "supported_instances": value.get(ADVERTISING_MANAGER, {}).get(
                    "SupportedInstances"
                ),
            }
            for path, value in adapters
        ]
        for path, value in adapters:
            address = value[ADAPTER].get("Address", "").upper()
            if self.adapter_address:
                matches = address == self.adapter_address
            else:
                matches = path.rsplit("/", 1)[-1] == self.adapter
            if matches:
                if self._task is not None and path != self._adapter_path:
                    raise ProbeError(
                        "Adapter changed during the test; start a new test"
                    )
                self._adapter_path = path
                self.adapter_address = address or None
                self._data["selected_adapter"] = path.rsplit("/", 1)[-1]
                self._data["adapter_identity_bound"] = bool(address)
                if not value[ADAPTER].get("Powered"):
                    raise ProbeError("Selected adapter is not powered")
                return
        raise ProbeError("Selected local adapter is unavailable")

    async def async_inspect(self) -> None:
        """Read capabilities without advertising or changing BlueZ settings."""
        async with self._lock:
            if self._task is not None:
                return
            try:
                await self._read_adapter()
                self._data["state"] = "idle"
                self._data["last_error"] = None
            except Exception as error:
                self._data["state"] = "adapter_unavailable"
                self._data["last_error"] = self._error_text(error)
                if self._bus is not None:
                    self._bus.disconnect()
                    self._bus = None
            self._publish()

    def _authorize(self, options: dict) -> None:
        device = options.get("device")
        expected = f"{self._adapter_path}/dev_{self.projector.replace(':', '_')}"
        if device is None or device.value != expected:
            raise DBusError(
                "org.bluez.Error.NotAuthorized",
                "Only the configured projector is allowed",
            )
        self._data["target_read_observed"] = True
        self._observe_check("target_gatt_access")

    def _subscriptions_changed(self) -> None:
        self._observe_connection()
        self._publish()

    def _advertisement_released(self) -> None:
        self._data["advertisement_registered"] = False
        if self._data["state"] == "advertising":
            self._data["state"] = "checking"
        self._publish()

    def _observe_connection(self) -> None:
        if self._application is None:
            return
        target_path = f"{self._adapter_path}/dev_{self.projector.replace(':', '_')}"
        target = self._objects.get(target_path, {}).get(DEVICE, {})
        connected = bool(target.get("Connected"))
        paired = bool(target.get("Paired"))
        bonded = bool(target.get("Bonded"))
        if (
            (self._data["projector_connected"] and not connected)
            or (self._data["projector_paired"] and not paired)
            or (self._data["projector_bonded"] and not bonded)
        ):
            self._application.keyboard.notifying = False
            self._application.consumer.notifying = False
            self._data["target_read_observed"] = False
        other_count = sum(
            1
            for path, interfaces in self._objects.items()
            if path.startswith(self._adapter_path + "/dev_")
            and path != target_path
            and interfaces.get(DEVICE, {}).get("Connected")
        )
        keyboard = self._application.keyboard.notifying
        consumer = self._application.consumer.notifying
        ready = bool(
            connected
            and paired
            and bonded
            and keyboard
            and consumer
            and not other_count
            and self._data["target_read_observed"]
        )
        self._data.update(
            {
                "projector_connected": connected,
                "projector_paired": paired,
                "projector_bonded": bonded,
                "keyboard_subscribed": keyboard,
                "consumer_subscribed": consumer,
                "other_connected_devices": other_count,
                "hid_ready": ready,
                "state": "hid_ready"
                if ready
                else "connected"
                if connected
                else "advertising"
                if self._data["advertisement_registered"]
                else "checking",
            }
        )
        if connected:
            self._observe_check("projector_connection")
        if paired:
            self._observe_check("projector_paired")
        if paired and bonded:
            self._observe_check("projector_bond")
        if keyboard:
            self._observe_check("keyboard_subscription")
        if consumer:
            self._observe_check("consumer_subscription")
        if ready:
            self._observe_check("hid_subscriptions_with_exclusive_target_connection")

    async def _open_pairing_window(self) -> None:
        properties = self._objects[self._adapter_path][ADAPTER]
        if not properties.get("Pairable"):
            timeout = properties.get("PairableTimeout")
            if not isinstance(timeout, int) or not self.adapter_address:
                raise ProbeError(
                    "Cannot safely bound and restore adapter pairing settings"
                )
            self._original_pairable_timeout = timeout
            self._data["pairing_settings_restored"] = False
            # Set the daemon's timeout first: a crashed HA process must not leave
            # an adapter that was non-pairable accepting new pairings forever.
            await self._bus.set_adapter_property(
                self._adapter_path,
                "PairableTimeout",
                Variant("u", self._seconds),
                owner=self._owner,
            )
            self._pairable_attempted = True
            await self._bus.set_adapter_property(
                self._adapter_path,
                "Pairable",
                Variant("b", True),
                owner=self._owner,
            )
            await self._read_adapter()
            properties = self._objects[self._adapter_path][ADAPTER]
            if (
                not properties.get("Pairable")
                or properties.get("PairableTimeout") != self._seconds
            ):
                raise ProbeError("BlueZ did not enable the bounded pairing window")
            self._data["pairing_window_opened"] = True
        self._observe_check("adapter_pairable")

    async def _restore_pairing_settings(self) -> None:
        original_timeout = self._original_pairable_timeout
        if original_timeout is None:
            return
        try:
            if await self._bus.get_owner() != self._owner:
                raise ProbeError("BlueZ changed; pairing settings restoration skipped")
            objects = await self._bus.get_objects()
            properties = objects.get(self._adapter_path, {}).get(ADAPTER, {})
            if properties.get("Address", "").upper() != self.adapter_address:
                raise ProbeError(
                    "Adapter changed; pairing settings restoration skipped"
                )
            timeout = properties.get("PairableTimeout")
            if not self._pairable_attempted and timeout == original_timeout:
                self._data["pairing_settings_restored"] = True
                return
            if timeout != self._seconds:
                raise ProbeError(
                    "Pairing settings changed externally; restoration skipped"
                )
            if self._pairable_attempted and properties.get("Pairable"):
                await self._bus.set_adapter_property(
                    self._adapter_path,
                    "Pairable",
                    Variant("b", False),
                    owner=self._owner,
                )
            # Confirm pairing is closed before restoring a possibly unlimited
            # timeout, including after a cancelled or ambiguous property write.
            objects = await self._bus.get_objects()
            properties = objects.get(self._adapter_path, {}).get(ADAPTER, {})
            if properties.get("Pairable") is not False:
                raise ProbeError(
                    "Pairing did not close; leaving the finite timeout in place"
                )
            if original_timeout != self._seconds:
                await self._bus.set_adapter_property(
                    self._adapter_path,
                    "PairableTimeout",
                    Variant("u", original_timeout),
                    owner=self._owner,
                )
            self._data["pairing_settings_restored"] = True
        finally:
            self._original_pairable_timeout = None
            self._pairable_attempted = False

    async def async_start(self) -> None:
        """Advertise the test HID service for a bounded, user-started window."""
        async with self._lock:
            if self._task is not None:
                return
            self._data = self._initial_data()
            self._data["state"] = "checking"
            self._publish()
            try:
                await self._read_adapter()
                lease = self.adapter_address or self._adapter_path
                if lease in _ACTIVE_ADAPTERS:
                    raise ProbeError("Another Titan test is using this adapter")
                _ACTIVE_ADAPTERS[lease] = self
                self._lease = lease
                interfaces = self._objects[self._adapter_path]
                if (
                    GATT_MANAGER not in interfaces
                    or ADVERTISING_MANAGER not in interfaces
                ):
                    raise ProbeError(
                        "Adapter does not expose GATT and advertising managers"
                    )
                advertising = interfaces[ADVERTISING_MANAGER]
                if advertising.get("ActiveInstances", 0) >= advertising.get(
                    "SupportedInstances", 0
                ):
                    raise ProbeError(
                        "No free advertising instance; "
                        "existing advertisements were left running"
                    )
                roles = interfaces[ADAPTER].get("Roles", [])
                if roles and not ({"peripheral", "central-peripheral"} & set(roles)):
                    raise ProbeError("Adapter does not report a peripheral role")
                self._data["pairable_at_start"] = interfaces[ADAPTER].get(
                    "Pairable", False
                )
                self._data["pairable_timeout_at_start"] = interfaces[ADAPTER].get(
                    "PairableTimeout"
                )
                self._data["discovery_at_start"] = interfaces[ADAPTER].get(
                    "Discovering", False
                )
                self._owner = await self._bus.get_owner()
                self._application = GattApplication(
                    self._path, self._authorize, self._subscriptions_changed
                )
                advertisement = Advertisement(
                    self._advertisement_path,
                    self._seconds,
                    self._advertisement_released,
                )
                for obj in [
                    self._application,
                    *self._application.objects,
                    advertisement,
                ]:
                    self._bus.export(obj.path, obj)
                    self._exported.append(obj.path)
                self._gatt_attempted = True
                await self._bus.register_application(self._adapter_path, self._path)
                self._data["gatt_registered"] = True
                self._observe_check("gatt_registration")
                self._advertising_attempted = True
                await self._bus.register_advertisement(
                    self._adapter_path, advertisement.path
                )
                self._data["advertisement_registered"] = True
                self._observe_check("connectable_advertisement_registration")
                await self._open_pairing_window()
                self._data["state"] = "advertising"
                self._task = asyncio.create_task(self._run_window())
            except asyncio.CancelledError:
                await self._cleanup()
                self._data["state"] = "stopped"
                self._publish()
                raise
            except Exception as error:
                await self._cleanup()
                self._data["state"] = "error"
                self._data["last_error"] = self._error_text(error)
                self._publish()
                raise ProbeError(self._data["last_error"]) from error
            self._publish()

    async def _run_window(self) -> None:
        deadline = monotonic() + self._seconds
        try:
            while monotonic() < deadline:
                await asyncio.sleep(min(2, max(0, deadline - monotonic())))
                async with self._lock:
                    if monotonic() >= deadline:
                        break
                    if await self._bus.get_owner() != self._owner:
                        raise ProbeError("BlueZ restarted; start a new test")
                    await self._read_adapter()
                    self._data["discovery_during_test"] = self._objects[
                        self._adapter_path
                    ][ADAPTER].get("Discovering", False)
                    self._data["pairable_during_test"] = self._objects[
                        self._adapter_path
                    ][ADAPTER].get("Pairable", False)
                    self._observe_connection()
                    self._publish()
            async with self._lock:
                await self._cleanup()
                self._data["state"] = "completed"
                self._task = None
                self._publish()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            async with self._lock:
                await self._cleanup()
                self._data["state"] = "error"
                self._data["last_error"] = self._error_text(error)
                self._task = None
                self._publish()

    async def _cleanup(self) -> None:
        if self._bus is not None:
            for attempted, method, path in [
                (
                    self._advertising_attempted,
                    self._bus.unregister_advertisement,
                    self._advertisement_path,
                ),
                (self._gatt_attempted, self._bus.unregister_application, self._path),
            ]:
                if attempted:
                    try:
                        await method(self._adapter_path, path)
                    except Exception as error:
                        self._data["cleanup_errors"].append(self._error_text(error))
            for path in reversed(self._exported):
                try:
                    self._bus.unexport(path)
                except Exception as error:
                    self._data["cleanup_errors"].append(self._error_text(error))
            try:
                await self._restore_pairing_settings()
            except Exception as error:
                self._data["cleanup_errors"].append(self._error_text(error))
            try:
                self._bus.disconnect()
            except Exception as error:
                self._data["cleanup_errors"].append(self._error_text(error))
            self._bus = None
        if self._lease is not None:
            _ACTIVE_ADAPTERS.pop(self._lease, None)
            self._lease = None
        self._exported.clear()
        self._gatt_attempted = self._advertising_attempted = False
        self._application = None
        self._data.update(
            {
                "gatt_registered": False,
                "advertisement_registered": False,
                "projector_connected": False,
                "keyboard_subscribed": False,
                "consumer_subscribed": False,
                "hid_ready": False,
                "target_read_observed": False,
            }
        )

    async def async_stop(self) -> None:
        """Unregister only this test's objects, including on integration unload."""
        async with self._lock:
            if self._task is not None:
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)
                self._task = None
            await self._cleanup()
            if self._data["state"] not in ("completed", "error", "adapter_unavailable"):
                self._data["state"] = "stopped"
            self._publish()
