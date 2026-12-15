"""User-started, time-limited BlueZ peripheral feasibility experiment."""

import asyncio
from collections.abc import Callable
from copy import deepcopy
from time import monotonic

from dbus_fast import DBusError, Variant

from ..const import BLUETOOTH_TEST_SECONDS
from .agent import PairingAgent
from .dbus import (
    ADAPTER,
    ADVERTISING_MANAGER,
    DEVICE,
    GATT_MANAGER,
    BlueZBus,
    ProbeError,
)
from .gatt import Advertisement, GattApplication
from .profile import normalize_address, redact_error, uuid16

_ACTIVE_ADAPTERS: dict[str, BluetoothProbe] = {}


class BluetoothProbe:
    """Observe GATT/HID feasibility and allow one manual navigation test.

    A temporary agent authorizes only the configured projector. An explicit Pair
    request selects this application agent without requesting default-agent status.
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
        self._agent_path = f"/org/homeassistant/xgimi_titan/{entry_id}/agent"
        self._adapter_path = ""
        self._bus: BlueZBus | None = None
        self._application: GattApplication | None = None
        self._task: asyncio.Task | None = None
        self._bond_task: asyncio.Task | None = None
        self._bond_attempted = False
        self._deadline: float | None = None
        self._started: float | None = None
        self._unwatch: Callable | None = None
        self._agent_attempted = False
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
            "services_resolved": False,
            "last_active_observation": None,
            "end_reason": None,
            "navigation_test": {
                "attempts": 0,
                "result": "not_started",
                "press_queued": False,
                "release_queued": False,
                "error": None,
            },
            "hid_ready": False,
            "other_connected_devices": 0,
            "adapters": [],
            "checks_observed": [],
            "last_error": None,
            "cleanup_errors": [],
            "pairing_policy": "target_only_application_agent",
            "agent_registered": False,
            "default_agent_requested": False,
            "bonding_status": "not_started",
            "bonding_attempts": 0,
            "bluez_errors": [],
            "bluetooth_events": [],
            "events_dropped": 0,
            "gatt_operations": [],
            "gatt_operations_dropped": 0,
            "att_links_observed": [],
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

    def _event(self, event: str, result: str) -> None:
        events = self._data["bluetooth_events"]
        if len(events) >= 64:
            self._data["events_dropped"] += 1
            return
        elapsed = (
            int((monotonic() - self._started) * 1000)
            if self._started is not None
            else 0
        )
        events.append({"elapsed_ms": elapsed, "event": event, "result": result})

    def _remember_error(self, error: Exception, operation: str) -> None:
        name = getattr(error, "error_name", None) or getattr(error, "type", None)
        if not name:
            name = (
                "org.freedesktop.DBus.Error.Timeout"
                if isinstance(error, TimeoutError)
                else type(error).__name__
            )
        detail = {
            "operation": getattr(error, "operation", None) or operation,
            "name": name,
            "message": self._error_text(error),
        }
        if len(self._data["bluez_errors"]) < 64:
            self._data["bluez_errors"].append(detail)
        self._event(detail["operation"], name)

    def _target_path(self) -> str:
        return f"{self._adapter_path}/dev_{self.projector.replace(':', '_')}"

    def _gatt_trace(
        self,
        operation: str,
        uuid: str,
        options: dict,
        value: bytes | None,
        error_name: str | None,
    ) -> None:
        """Record protocol evidence without peer addresses or arbitrary payloads."""
        target = options.get("device")
        authorized = target is not None and target.value == self._target_path()
        link = options.get("link")
        link = (
            link.value
            if link is not None and link.value in ("LE", "BR/EDR")
            else "unknown"
        )
        if authorized and link not in self._data["att_links_observed"]:
            self._data["att_links_observed"].append(link)
        offset = options.get("offset", Variant("q", 0)).value
        record = {
            "elapsed_ms": (
                int((monotonic() - self._started) * 1000)
                if self._started is not None
                else 0
            ),
            "operation": operation,
            "uuid": uuid,
            "target": authorized,
            "link": link,
            "offset": offset if type(offset) is int and 0 <= offset <= 65535 else None,
            "length": len(value) if value is not None else None,
            "result": error_name or "accepted",
        }
        # These public metadata values identify the emulated profile; report
        # payloads and arbitrary client writes must never enter diagnostics.
        if (
            authorized
            and value is not None
            and not error_name
            and operation == "ReadValue"
            and uuid in (uuid16(0x2A4A), uuid16(0x2A50), uuid16(0x2908))
        ):
            record["metadata_hex"] = value.hex()
        if (
            authorized
            and uuid in (uuid16(0x2A4C), uuid16(0x2A4E))
            and value in (b"\x00", b"\x01")
        ):
            record["mode_hex"] = value.hex()
        if len(self._data["gatt_operations"]) < 64:
            self._data["gatt_operations"].append(record)
        else:
            self._data["gatt_operations_dropped"] += 1
        self._publish()

    def _agent_allowed(self, device: str) -> bool:
        return bool(
            self._deadline is not None
            and monotonic() < self._deadline
            and self._agent_attempted
            and device == self._target_path()
        )

    def _agent_event(self, method: str, result: str) -> None:
        self._event(f"Agent1.{method}", result)
        if method == "Release":
            self._data["agent_registered"] = False
            self._agent_attempted = False
        if result == "rejected_interactive_prompt":
            self._data["last_error"] = (
                "BlueZ requested interactive PIN/passkey confirmation; "
                "this test supports Just Works pairing"
            )
        self._publish()

    def _device_changed(self, path: str, properties: dict | None) -> None:
        if self._deadline is None or monotonic() >= self._deadline:
            return
        if properties is None:
            self._objects.pop(path, None)
        else:
            self._objects.setdefault(path, {}).setdefault(DEVICE, {}).update(properties)
        self._observe_connection()
        self._publish()

    def _maybe_bond(self) -> None:
        if (
            self._task is None
            or self._bond_attempted
            or not self._agent_allowed(self._target_path())
            or not self._data["projector_connected"]
            or self._data["projector_bonded"]
        ):
            return
        self._bond_attempted = True
        self._bond_task = asyncio.create_task(self._request_bond())

    async def _request_bond(self) -> None:
        try:
            if await self._bus.get_owner() != self._owner:
                raise ProbeError("BlueZ restarted before bonding", operation="Pair")
            await self._read_adapter()
            target = self._objects.get(self._target_path(), {}).get(DEVICE, {})
            if not self._agent_allowed(self._target_path()) or not target.get(
                "Connected"
            ):
                self._data["bonding_status"] = "connection_lost_before_request"
                self._observe_connection()
                return
            if target.get("Bonded"):
                self._data["bonding_status"] = "bond_already_present"
                self._observe_connection()
                return
            self._data["bonding_attempts"] += 1
            self._data["bonding_status"] = "pending"
            self._data["state"] = "bonding"
            self._event("Device1.Pair", "requested")
            self._publish()
            await self._bus.pair(
                self._target_path(),
                owner=self._owner,
                wait_seconds=max(0.001, min(30, self._deadline - monotonic())),
            )
            self._data["bonding_status"] = "request_succeeded"
            self._event("Device1.Pair", "request_succeeded")
            await self._read_adapter()
            self._observe_connection()
        except asyncio.CancelledError:
            self._data["bonding_status"] = "cancelled"
            self._event("Device1.Pair", "wait_cancelled_connection_closing")
            raise
        except Exception as error:
            self._remember_error(error, "Pair")
            name = getattr(error, "error_name", None)
            if name in ("org.bluez.Error.InProgress", "org.bluez.Error.AlreadyExists"):
                self._data["bonding_status"] = (
                    "in_progress_elsewhere"
                    if name.endswith("InProgress")
                    else "already_exists"
                )
            else:
                if self._data["bonding_status"] != "request_succeeded":
                    self._data["bonding_status"] = (
                        "timed_out"
                        if isinstance(error, TimeoutError)
                        or name == "org.freedesktop.DBus.Error.Timeout"
                        else "failed"
                    )
                self._data["last_error"] = self._error_text(error)
            self._observe_connection()
        finally:
            self._publish()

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
                self._remember_error(error, "inspect")
                if self._bus is not None:
                    self._bus.disconnect()
                    self._bus = None
            self._publish()

    def _authorize(self, options: dict) -> None:
        device = options.get("device")
        expected = self._target_path()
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
        target_path = self._target_path()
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
        observation = {
            "projector_connected": connected,
            "projector_paired": paired,
            "projector_bonded": bonded,
            "services_resolved": bool(target.get("ServicesResolved")),
            "keyboard_subscribed": keyboard,
            "consumer_subscribed": consumer,
            "target_read_observed": self._data["target_read_observed"],
            "hid_ready": ready,
            "other_connected_devices": other_count,
        }
        for key, event in {
            "projector_connected": "Device1.Connected",
            "projector_paired": "Device1.Paired",
            "projector_bonded": "Device1.Bonded",
            "services_resolved": "Device1.ServicesResolved",
            "keyboard_subscribed": "HID.KeyboardSubscribed",
            "consumer_subscribed": "HID.ConsumerSubscribed",
            "hid_ready": "HID.Ready",
        }.items():
            if self._data.get(key) != observation[key]:
                self._event(event, str(observation[key]).lower())
        if self._deadline is not None:
            self._data["last_active_observation"] = {
                "elapsed_ms": int((monotonic() - self._started) * 1000),
                **observation,
            }
        self._data["services_resolved"] = observation["services_resolved"]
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
                else "bonding"
                if connected and self._data["bonding_status"] == "pending"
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
        self._maybe_bond()

    async def async_test_down_arrow(self) -> None:
        """Send one 100 ms Down key and release, only during a ready test."""
        async with self._lock:
            result = {
                "attempts": self._data["navigation_test"]["attempts"] + 1,
                "result": "checking",
                "press_queued": False,
                "release_queued": False,
                "error": None,
            }
            self._data["navigation_test"] = result
            keyboard = None
            pressed = False
            try:
                if self._deadline is None or monotonic() >= self._deadline:
                    raise ProbeError(
                        "Start a test and wait for HID ready before testing a key"
                    )
                if await self._bus.get_owner() != self._owner:
                    raise ProbeError("BlueZ restarted; start a new test")
                await self._read_adapter()
                self._observe_connection()
                if self._deadline is None or monotonic() >= self._deadline:
                    raise ProbeError(
                        "The test window ended before the key could be sent"
                    )
                if not self._data["hid_ready"]:
                    raise ProbeError(
                        "Wait for HID ready with no other adapter peers connected"
                    )
                keyboard = self._application.keyboard
                pressed = True  # A failed emit can still have queued its signal.
                keyboard.notify_input(bytes.fromhex("0000510000000000"))
                result["press_queued"] = True
                result["result"] = "press_queued"
                self._event("navigation.down", "press_queued")
                self._publish()
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                result["result"] = "cancelled"
                self._event("navigation.down", "cancelled")
                raise
            except Exception as error:
                result["result"] = "failed"
                result["error"] = self._error_text(error)
                self._remember_error(error, "test_down_arrow")
                raise ProbeError(result["error"]) from error
            finally:
                if pressed:
                    # No await before key-up: a D-Bus snapshot roundtrip could
                    # lengthen a 100 ms tap. Signals maintain the current guard.
                    if (
                        self._application is not None
                        and keyboard is self._application.keyboard
                        and self._data["projector_connected"]
                        and self._data["projector_paired"]
                        and self._data["projector_bonded"]
                        and keyboard.notifying
                        and not self._data["other_connected_devices"]
                    ):
                        try:
                            keyboard.notify_input(bytes(8))
                            result["release_queued"] = True
                            self._event("navigation.down", "release_queued")
                        except Exception as error:
                            result["error"] = self._error_text(error)
                            result["result"] = "release_failed"
                            self._remember_error(error, "release_down_arrow")
                    else:
                        result["result"] = "release_skipped_connection_changed"
                        self._event(
                            "navigation.down", "release_skipped_connection_changed"
                        )
                    if result["result"] == "press_queued" and result["release_queued"]:
                        result["result"] = "queued"
                    # A reconnect must never read a stale key-down value even
                    # when the link disappeared before key-up could be queued.
                    keyboard.value = bytes(8)
                self._publish()
            if result["result"] != "queued":
                raise ProbeError(
                    result["error"] or "Connection changed before key release"
                )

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
            self._started = monotonic()
            self._bond_attempted = False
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
                    self._path,
                    self._authorize,
                    self._subscriptions_changed,
                    self._gatt_trace,
                )
                agent = PairingAgent(
                    self._agent_path, self._agent_allowed, self._agent_event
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
                    agent,
                ]:
                    self._bus.export(obj.path, obj)
                    self._exported.append(obj.path)
                self._gatt_attempted = True
                await self._bus.register_application(self._adapter_path, self._path)
                self._data["gatt_registered"] = True
                self._observe_check("gatt_registration")
                self._deadline = monotonic() + self._seconds
                self._agent_attempted = True
                await self._bus.register_agent(self._agent_path, owner=self._owner)
                self._data["agent_registered"] = True
                self._observe_check("pairing_agent_registration")
                self._unwatch = await self._bus.watch_devices(
                    self._adapter_path, self._owner, self._device_changed
                )
                self._advertising_attempted = True
                await self._bus.register_advertisement(
                    self._adapter_path, advertisement.path
                )
                self._data["advertisement_registered"] = True
                self._observe_check("connectable_advertisement_registration")
                await self._open_pairing_window()
                self._data["state"] = "advertising"
                self._task = asyncio.create_task(self._run_window())
                self._observe_connection()
            except asyncio.CancelledError:
                await self._cleanup("start_cancelled")
                self._data["state"] = "stopped"
                self._publish()
                raise
            except Exception as error:
                await self._cleanup("start_failed")
                self._data["state"] = "error"
                self._data["last_error"] = self._error_text(error)
                self._remember_error(error, "start_test")
                self._publish()
                raise ProbeError(self._data["last_error"]) from error
            self._publish()

    async def _run_window(self) -> None:
        deadline = self._deadline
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
                await self._cleanup("window_expired")
                self._data["state"] = "completed"
                self._task = None
                self._publish()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            async with self._lock:
                await self._cleanup("monitor_failed")
                self._data["state"] = "error"
                self._data["last_error"] = self._error_text(error)
                self._remember_error(error, "monitor")
                self._task = None
                self._publish()

    async def _cleanup(self, reason: str = "stopped") -> None:
        if (
            self._deadline is not None
            or self._application is not None
            or self._data["end_reason"] is None
        ):
            self._data["end_reason"] = reason
            self._event("test.cleanup", reason)
        self._deadline = None
        if self._unwatch is not None:
            self._unwatch()
            self._unwatch = None
        if self._bond_task is not None:
            if not self._bond_task.done():
                self._bond_task.cancel()
            await asyncio.gather(self._bond_task, return_exceptions=True)
            self._bond_task = None
        if self._bus is not None:
            if self._agent_attempted:
                try:
                    await self._bus.unregister_agent(
                        self._agent_path, owner=self._owner
                    )
                except Exception as error:
                    self._data["cleanup_errors"].append(self._error_text(error))
                    self._remember_error(error, "UnregisterAgent")
                self._agent_attempted = False
            self._data["agent_registered"] = False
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
                        self._remember_error(error, "unregister")
            for path in reversed(self._exported):
                try:
                    self._bus.unexport(path)
                except Exception as error:
                    self._data["cleanup_errors"].append(self._error_text(error))
            try:
                await self._restore_pairing_settings()
            except Exception as error:
                self._data["cleanup_errors"].append(self._error_text(error))
                self._remember_error(error, "restore_pairing_settings")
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
