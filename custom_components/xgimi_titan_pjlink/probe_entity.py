"""Shared identity for Bluetooth feasibility entities."""

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import TitanConfigEntry
from .const import DOMAIN
from .probe_coordinator import BluetoothProbeCoordinator


class ProbeEntity(CoordinatorEntity[BluetoothProbeCoordinator]):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: TitanConfigEntry, key: str) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="XGIMI",
            model="Bluetooth feasibility test",
        )
