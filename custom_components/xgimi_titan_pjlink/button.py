"""User-initiated test controls, without projector power commands."""

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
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
    async_add_entities(
        [
            ProbeButton(entry, action)
            for action in ("start_test", "stop_test", "test_down_arrow")
        ]
    )


class ProbeButton(ProbeEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:bluetooth"

    def __init__(self, entry: TitanConfigEntry, action: str) -> None:
        super().__init__(entry, action)
        self._action = action

    async def async_press(self) -> None:
        if self._action == "start_test":
            await self.coordinator.async_start()
        elif self._action == "test_down_arrow":
            await self.coordinator.async_test_down_arrow()
        else:
            await self.coordinator.async_stop()
