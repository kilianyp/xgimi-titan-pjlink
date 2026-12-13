"""A power switch backed exclusively by confirmed PJLink state."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import TitanConfigEntry
from .const import DOMAIN
from .coordinator import TitanCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TitanConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the projector's power switch."""
    async_add_entities([TitanPowerSwitch(entry)])


class TitanPowerSwitch(CoordinatorEntity[TitanCoordinator], SwitchEntity):
    """Represent running or warming up as on, standby or cooling down as off."""

    _attr_has_entity_name = True
    _attr_translation_key = "power"
    _attr_icon = "mdi:projector"

    def __init__(self, entry: TitanConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.entry_id}_power"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="XGIMI",
            model="Titan (PJLink)",
        )

    @property
    def is_on(self) -> bool | None:
        """Return only a successfully queried state."""
        if not self.coordinator.last_update_success or self.coordinator.data is None:
            return None
        return self.coordinator.data.is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Request power on and refresh actual state."""
        await self.coordinator.async_set_power(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Request power off and refresh actual state."""
        await self.coordinator.async_set_power(False)
