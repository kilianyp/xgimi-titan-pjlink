"""XGIMI Titan power control and experimental Bluetooth testing."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant

from .const import CONF_CONTROL_MODE, MODE_BLUETOOTH, MODE_PJLINK
from .coordinator import TitanCoordinator
from .pjlink import PJLinkClient
from .probe_coordinator import BluetoothProbeCoordinator

type TitanConfigEntry = ConfigEntry[TitanCoordinator | BluetoothProbeCoordinator]

_PLATFORMS = [Platform.SWITCH]
_BLUETOOTH_PLATFORMS = [Platform.BUTTON, Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: TitanConfigEntry) -> bool:
    """Load the entities for the chosen mode."""
    if entry.data.get(CONF_CONTROL_MODE, MODE_PJLINK) == MODE_BLUETOOTH:
        coordinator = BluetoothProbeCoordinator(hass, entry)
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(
            entry, _BLUETOOTH_PLATFORMS
        )
        return True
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
    """Unload entities and release the coordinator's resources."""
    platforms = (
        _BLUETOOTH_PLATFORMS
        if entry.data.get(CONF_CONTROL_MODE, MODE_PJLINK) == MODE_BLUETOOTH
        else _PLATFORMS
    )
    return await hass.config_entries.async_unload_platforms(entry, platforms)
