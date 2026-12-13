"""Exercise Configure, automatic reload, and the resulting polling cadence."""

from datetime import timedelta

import probatio
import pytest
from homeassistant.const import STATE_OFF
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_fire_time_changed_exact,
)

from custom_components.xgimi_titan_pjlink.const import DOMAIN

_ENTITY = "switch.titan_noir_max_power"


@pytest.mark.parametrize("options", [{}, {"scan_interval": 45}])
async def test_options_show_current_interval(hass, config_entry, mock_client, options):
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, "scan_interval": 17},
        options=options,
    )
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    fields = probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert len(fields) == 1
    assert fields[0]["name"] == "scan_interval"
    assert fields[0]["default"] == options.get("scan_interval", 17)
    mock_client.get_power.assert_not_awaited()


@pytest.mark.parametrize("interval", [0, 3601, "invalid"])
async def test_options_reject_invalid_interval(hass, config_entry, interval):
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    with pytest.raises(probatio.Invalid):
        result["data_schema"]({"scan_interval": interval})
    assert not config_entry.options


@pytest.mark.parametrize("interval", [1, 30, 3600])
async def test_options_apply_and_preserve_identity(
    hass, config_entry, mock_client, freezer, interval
):
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    original = registry.async_get(_ENTITY)
    original_data = dict(config_entry.data)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": interval}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {"scan_interval": interval}
    assert dict(config_entry.data) == original_data
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    current = registry.async_get(_ENTITY)
    assert current.id == original.id
    assert current.unique_id == original.unique_id
    assert current.device_id == original.device_id
    assert hass.states.get(_ENTITY).state == STATE_OFF
    assert config_entry.runtime_data.update_interval == timedelta(seconds=interval)

    # The previous timer must stop and the selected interval must govern polls.
    mock_client.get_power.reset_mock()
    freezer.tick(timedelta(seconds=interval - 1))
    # The regular helper advances timers an extra 500 ms, which can include
    # a one-second poll. Keep this check strictly before the next deadline.
    async_fire_time_changed_exact(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    mock_client.get_power.assert_not_awaited()
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    mock_client.get_power.assert_awaited_once()

    # Reopening Configure and reloading both retain the saved setting.
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["data_schema"]({}) == {"scan_interval": interval}
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.runtime_data.update_interval == timedelta(seconds=interval)
