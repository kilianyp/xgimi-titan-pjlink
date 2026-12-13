"""Redacted configuration and experimental BlueZ observations."""

import platform
from importlib.metadata import version

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_NAME, __version__
from homeassistant.core import HomeAssistant

from . import TitanConfigEntry
from .const import (
    CONF_ADAPTER_ADDRESS,
    CONF_CONTROL_MODE,
    CONF_PROJECTOR_ADDRESS,
    MODE_BLUETOOTH,
    MODE_PJLINK,
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TitanConfigEntry
) -> dict:
    mode = entry.data.get(CONF_CONTROL_MODE, MODE_PJLINK)
    data = {
        "home_assistant_version": __version__,
        "platform": platform.system(),
        "control_mode": mode,
        "configuration": async_redact_data(
            dict(entry.data),
            {CONF_HOST, CONF_NAME, CONF_PROJECTOR_ADDRESS, CONF_ADAPTER_ADDRESS},
        ),
    }
    if mode == MODE_BLUETOOTH:
        data["dbus_fast_version"] = version("dbus-fast")
        data["bluetooth_test"] = entry.runtime_data.backend.data
    else:
        data["last_update_success"] = entry.runtime_data.last_update_success
        state = entry.runtime_data.data
        data["power_state"] = state.name if state is not None else None
    return data
