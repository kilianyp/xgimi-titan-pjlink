"""UI configuration for a PJLink power endpoint."""

from typing import Any

import homeassistant.helpers.config_validation as cv
import probatio
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import DEFAULT_NAME, DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DOMAIN
from .pjlink import AuthenticationRequired, PJLinkClient, PJLinkError

_NONEMPTY_STRING = probatio.All(cv.string, probatio.Strip, probatio.Length(min=1))
_SCAN_INTERVAL = probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=3600))
_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME, default=DEFAULT_NAME): _NONEMPTY_STRING,
        probatio.Required(CONF_HOST): probatio.All(
            _NONEMPTY_STRING, probatio.Match(r"^[^\s/.][^\s/]*$")
        ),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
        probatio.Required(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): _SCAN_INTERVAL,
    }
)


class TitanConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create one config entry per projector endpoint."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> TitanOptionsFlow:
        """Expose the Configure button for an existing projector."""
        return TitanOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show connection settings and test a power query before saving them."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = {
                **user_input,
                CONF_NAME: user_input[CONF_NAME].strip(),
                CONF_HOST: user_input[CONF_HOST].strip().lower().rstrip("."),
            }
            # No serial-number command is needed. Match endpoints instead of
            # pretending that an IP address is a permanent hardware identifier.
            self._async_abort_entries_match(
                {CONF_HOST: user_input[CONF_HOST], CONF_PORT: user_input[CONF_PORT]}
            )
            try:
                await PJLinkClient(
                    user_input[CONF_HOST], user_input[CONF_PORT]
                ).get_power()
            except AuthenticationRequired:
                errors["base"] = "auth_required"
            except PJLinkError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=user_input[CONF_NAME], data=user_input
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_SCHEMA, user_input),
            errors=errors,
        )


class TitanOptionsFlow(config_entries.OptionsFlowWithReload):
    """Change polling settings while retaining the existing device and entity."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show the current polling interval and save the selected value."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, self.config_entry.data[CONF_SCAN_INTERVAL]
        )
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_SCAN_INTERVAL, default=interval
                    ): _SCAN_INTERVAL,
                }
            ),
        )
