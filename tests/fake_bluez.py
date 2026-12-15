"""A system BlueZ double with no controller or radio access."""

from copy import deepcopy

from custom_components.xgimi_titan_pjlink.bluetooth.dbus import (
    ADAPTER,
    ADVERTISING_MANAGER,
    DEVICE,
    GATT_MANAGER,
)

PROJECTOR = "11:22:33:44:55:66"
ADAPTER_ADDRESS = "AA:BB:CC:DD:EE:FF"
ADAPTER_PATH = "/org/bluez/hci0"
DEVICE_PATH = ADAPTER_PATH + "/dev_" + PROJECTOR.replace(":", "_")


class FakeBlueZ:
    def __init__(self):
        self.objects = {
            ADAPTER_PATH: {
                ADAPTER: {
                    "Address": ADAPTER_ADDRESS,
                    "Powered": True,
                    "Pairable": False,
                    "PairableTimeout": 0,
                    "Discovering": True,
                    "Roles": ["central", "peripheral"],
                    "Modalias": "usb:v0000p0000d0000",
                },
                GATT_MANAGER: {},
                ADVERTISING_MANAGER: {"ActiveInstances": 0, "SupportedInstances": 1},
            },
            DEVICE_PATH: {
                DEVICE: {"Connected": False, "Paired": False, "Bonded": False}
            },
        }
        self.owner = ":1.42"
        self.calls = []
        self.exported = {}
        self.failures = {}
        self.device_changed = None
        self.pair_gate = None
        self.pair_pending = False

    def _record(self, method, *args):
        self.calls.append((method, *args))
        if method in self.failures:
            raise self.failures[method]

    async def connect(self):
        self._record("connect")

    async def get_objects(self):
        self._record("get_objects")
        return deepcopy(self.objects)

    async def get_owner(self):
        self._record("get_owner")
        return self.owner

    def export(self, path, interface):
        self._record("export", path)
        self.exported[path] = interface

    def unexport(self, path):
        self._record("unexport", path)
        self.exported.pop(path)

    def disconnect(self):
        self._record("disconnect")
        self.exported.clear()
        self.device_changed = None
        self.pair_pending = False

    async def register_application(self, adapter, path):
        self._record("register_application", adapter, path)

    async def unregister_application(self, adapter, path):
        self._record("unregister_application", adapter, path)

    async def register_advertisement(self, adapter, path):
        self._record("register_advertisement", adapter, path)

    async def unregister_advertisement(self, adapter, path):
        self._record("unregister_advertisement", adapter, path)

    async def set_adapter_property(self, adapter, name, value, *, owner):
        self._record("set_adapter_property", adapter, name, value.value)
        if owner != self.owner:
            raise RuntimeError("BlueZ owner changed")
        if name in self.failures:
            raise self.failures[name]
        self.objects[adapter][ADAPTER][name] = value.value

    async def register_agent(self, path, *, owner):
        self._record("register_agent", path, owner)

    async def unregister_agent(self, path, *, owner):
        self._record("unregister_agent", path, owner)

    async def watch_devices(self, adapter, owner, changed):
        self._record("watch_devices", adapter, owner)
        self.device_changed = changed

        def unwatch():
            self.device_changed = None

        return unwatch

    def emit_device(self, path=DEVICE_PATH, **properties):
        self.objects.setdefault(path, {}).setdefault(DEVICE, {}).update(properties)
        if self.device_changed:
            self.device_changed(path, properties)

    async def pair(self, path, *, owner, wait_seconds):
        self._record("pair", path, owner, wait_seconds)
        self.pair_pending = True
        if self.pair_gate is not None:
            await self.pair_gate.wait()
        self.pair_pending = False
