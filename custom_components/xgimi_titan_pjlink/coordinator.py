"""Poll confirmed projector state using Home Assistant's update coordinator."""

import logging
from datetime import timedelta
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import COMMAND_FOLLOWUP_SECONDS, DOMAIN, TRANSITION_INTERVAL
from .pjlink import PJLinkClient, PJLinkCommandError, PJLinkError, PowerState

_LOGGER = logging.getLogger(__name__)


class TitanCoordinator(DataUpdateCoordinator[PowerState]):
    """Keep the power switch synchronized with the projector."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: PJLinkClient,
        scan_interval: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
            always_update=False,
        )
        self.client = client
        self._normal_interval = timedelta(seconds=scan_interval)
        self._target: bool | None = None
        self._followup_until = 0.0

    async def _async_update_data(self) -> PowerState:
        """Query actual state; a failed connection never means standby."""
        try:
            state = await self.client.get_power()
        except PJLinkError as err:
            self.update_interval = self._normal_interval
            raise UpdateFailed(str(err)) from err

        if self._target == state.is_on and not state.is_transitioning:
            self._target = None
        waiting = self._target is not None and monotonic() < self._followup_until
        self.update_interval = (
            min(self._normal_interval, timedelta(seconds=TRANSITION_INTERVAL))
            if state.is_transitioning or waiting
            else self._normal_interval
        )
        return state

    async def async_set_power(self, on: bool) -> None:
        """Send the command and immediately refresh confirmed state."""
        try:
            await self.client.set_power(on)
        except PJLinkError as err:
            if not isinstance(err, PJLinkCommandError):
                self.async_set_update_error(UpdateFailed(str(err)))
            raise HomeAssistantError(str(err)) from err

        self._target = on
        self._followup_until = monotonic() + COMMAND_FOLLOWUP_SECONDS
        await self.async_refresh()
