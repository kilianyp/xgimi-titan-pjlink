"""Status of the user-started peripheral experiment."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TitanConfigEntry
from .probe_entity import ProbeEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TitanConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([ProbeStatusSensor(entry, "test_status")])


class ProbeStatusSensor(ProbeEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [
        "idle",
        "checking",
        "advertising",
        "connected",
        "bonding",
        "hid_ready",
        "stopped",
        "completed",
        "error",
        "adapter_unavailable",
    ]
    _attr_icon = "mdi:bluetooth"

    @property
    def native_value(self) -> str:
        return self.coordinator.data["state"]
