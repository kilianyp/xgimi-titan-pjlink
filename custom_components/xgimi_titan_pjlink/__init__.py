"""Home Assistant integration for XGIMI Titan PJLink power control."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant

from .coordinator import TitanCoordinator
from .pjlink import PJLinkClient

type TitanConfigEntry = ConfigEntry[TitanCoordinator]

_PLATFORMS = [Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: TitanConfigEntry) -> bool:
    """Validate the connection before loading the switch platform."""
    coordinator = TitanCoordinator(
        hass,
        entry,
        PJLinkClient(entry.data[CONF_HOST], entry.data[CONF_PORT]),
        entry.options.get(CONF_SCAN_INTERVAL, entry.data[CONF_SCAN_INTERVAL]),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TitanConfigEntry) -> bool:
    """Unload the switch; the coordinator owns its polling lifecycle."""
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
