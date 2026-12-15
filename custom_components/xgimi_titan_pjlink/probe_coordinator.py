"""Home Assistant lifecycle for the experimental peripheral test."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .bluetooth.dbus import ProbeError
from .bluetooth.probe import BluetoothProbe
from .const import CONF_ADAPTER, CONF_ADAPTER_ADDRESS, CONF_PROJECTOR_ADDRESS, DOMAIN

_LOGGER = logging.getLogger(__name__)


class BluetoothProbeCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} Bluetooth test"
        )
        self.entry = entry
        self.backend = BluetoothProbe(
            entry.entry_id,
            entry.data[CONF_PROJECTOR_ADDRESS],
            entry.data[CONF_ADAPTER],
            adapter_address=entry.data.get(CONF_ADAPTER_ADDRESS),
            changed=self._handle_probe_update,
        )
        entry.async_on_unload(self.backend.async_stop)
        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._async_shutdown)
        )

    async def _async_shutdown(self, event: Event) -> None:
        await self.backend.async_stop()

    @callback
    def _handle_probe_update(self) -> None:
        if self.backend.adapter_address and not self.entry.data.get(
            CONF_ADAPTER_ADDRESS
        ):
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={
                    **self.entry.data,
                    CONF_ADAPTER_ADDRESS: self.backend.adapter_address,
                },
            )
        self.async_set_updated_data(self.backend.data)

    async def _async_update_data(self) -> dict:
        await self.backend.async_inspect()
        return self.backend.data

    async def async_start(self) -> None:
        try:
            await self.backend.async_start()
        except ProbeError as error:
            raise HomeAssistantError(str(error)) from error

    async def async_stop(self) -> None:
        await self.backend.async_stop()

    async def async_test_down_arrow(self) -> None:
        try:
            await self.backend.async_test_down_arrow()
        except ProbeError as error:
            raise HomeAssistantError(str(error)) from error
