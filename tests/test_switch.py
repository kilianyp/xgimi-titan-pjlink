"""Validate state, commands, recovery, and lifecycle in real Home Assistant."""

from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.xgimi_titan_pjlink.const import DOMAIN
from custom_components.xgimi_titan_pjlink.pjlink import (
    PJLinkCommandError,
    PJLinkConnectionError,
    PowerState,
)

_ENTITY = "switch.titan_noir_max_power"


async def _setup(hass, config_entry):
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("power", "expected"),
    [
        (PowerState.STANDBY, STATE_OFF),
        (PowerState.RUNNING, STATE_ON),
        (PowerState.COOLING, STATE_OFF),
        (PowerState.WARMING, STATE_ON),
    ],
)
async def test_confirmed_power_and_device(
    hass, config_entry, mock_client, power, expected
):
    mock_client.get_power.return_value = power
    await _setup(hass, config_entry)
    assert hass.states.get(_ENTITY).state == expected
    entity = er.async_get(hass).async_get(_ENTITY)
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device.manufacturer == "XGIMI"
    assert device.name == "Titan Noir Max"
    assert entity.unique_id == f"{config_entry.entry_id}_power"


@pytest.mark.parametrize(
    ("service", "target", "confirmed", "expected"),
    [
        ("turn_on", True, PowerState.WARMING, STATE_ON),
        ("turn_off", False, PowerState.COOLING, STATE_OFF),
    ],
)
async def test_power_commands(
    hass, config_entry, mock_client, service, target, confirmed, expected
):
    await _setup(hass, config_entry)
    mock_client.get_power.return_value = confirmed
    await hass.services.async_call(
        "switch", service, {"entity_id": _ENTITY}, blocking=True
    )
    mock_client.set_power.assert_awaited_once_with(target)
    assert mock_client.get_power.await_count == 2
    assert hass.states.get(_ENTITY).state == expected
    assert config_entry.runtime_data.update_interval == timedelta(seconds=2)


async def test_command_ack_does_not_guess_state(hass, config_entry, mock_client):
    await _setup(hass, config_entry)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _ENTITY}, blocking=True
    )
    assert hass.states.get(_ENTITY).state == STATE_OFF
    assert config_entry.runtime_data.update_interval == timedelta(seconds=2)


async def test_polling_tracks_remote_and_returns_to_normal(
    hass, config_entry, mock_client, freezer
):
    await _setup(hass, config_entry)
    mock_client.get_power.return_value = PowerState.WARMING
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(_ENTITY).state == STATE_ON
    assert config_entry.runtime_data.update_interval == timedelta(seconds=2)
    mock_client.get_power.return_value = PowerState.RUNNING
    freezer.tick(timedelta(seconds=3))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert config_entry.runtime_data.update_interval == timedelta(seconds=10)


async def test_timeout_unavailable_and_automatic_recovery(
    hass, config_entry, mock_client, freezer
):
    mock_client.get_power.return_value = PowerState.RUNNING
    await _setup(hass, config_entry)
    mock_client.get_power.side_effect = PJLinkConnectionError("timeout")
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(_ENTITY).state == STATE_UNAVAILABLE
    mock_client.get_power.side_effect = None
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(_ENTITY).state == STATE_ON


async def test_failed_command_marks_unavailable(hass, config_entry, mock_client):
    await _setup(hass, config_entry)
    mock_client.set_power.side_effect = PJLinkConnectionError("timeout")
    with pytest.raises(HomeAssistantError, match="timeout"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _ENTITY}, blocking=True
        )
    assert hass.states.get(_ENTITY).state == STATE_UNAVAILABLE


async def test_rejected_command_keeps_confirmed_state(hass, config_entry, mock_client):
    await _setup(hass, config_entry)
    mock_client.set_power.side_effect = PJLinkCommandError("ERR3")
    with pytest.raises(HomeAssistantError, match="ERR3"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _ENTITY}, blocking=True
        )
    assert hass.states.get(_ENTITY).state == STATE_OFF


async def test_failed_refresh_after_acknowledgement(hass, config_entry, mock_client):
    await _setup(hass, config_entry)
    mock_client.get_power.side_effect = PJLinkConnectionError("timeout")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _ENTITY}, blocking=True
    )
    assert hass.states.get(_ENTITY).state == STATE_UNAVAILABLE


async def test_unreachable_during_setup_retries(hass, config_entry, mock_client):
    mock_client.get_power.side_effect = PJLinkConnectionError("offline")
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get(_ENTITY) is None


async def test_reload_and_unload_stop_polling(hass, config_entry, mock_client, freezer):
    await _setup(hass, config_entry)
    unique_id = er.async_get(hass).async_get(_ENTITY).unique_id
    mock_client.get_power.return_value = PowerState.RUNNING
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(_ENTITY).state == STATE_ON
    assert er.async_get(hass).async_get(_ENTITY).unique_id == unique_id
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(_ENTITY).state == STATE_UNAVAILABLE
    mock_client.get_power.reset_mock()
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    mock_client.get_power.assert_not_awaited()


async def test_home_assistant_with_tcp_projector(hass, projector_server):
    """Use actual TCP for setup, services, remote changes, recovery, and reload."""
    projector = await projector_server()
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pjlink"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "Titan Noir Max",
            "host": "127.0.0.1",
            "port": projector.port,
            "scan_interval": 10,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert hass.states.get(_ENTITY).state == STATE_OFF

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _ENTITY}, blocking=True
    )
    assert projector.state == PowerState.RUNNING
    assert hass.states.get(_ENTITY).state == STATE_ON
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": _ENTITY}, blocking=True
    )
    assert projector.state == PowerState.STANDBY
    assert hass.states.get(_ENTITY).state == STATE_OFF

    projector.state = PowerState.WARMING
    await entry.runtime_data.async_refresh()
    assert hass.states.get(_ENTITY).state == STATE_ON

    projector.server.close()
    await projector.server.wait_closed()
    await entry.runtime_data.async_refresh()
    assert hass.states.get(_ENTITY).state == STATE_UNAVAILABLE
    await projector.start(projector.port)
    projector.state = PowerState.RUNNING
    await entry.runtime_data.async_refresh()
    assert hass.states.get(_ENTITY).state == STATE_ON
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(_ENTITY).state == STATE_ON
    assert set(projector.commands) == {b"%1POWR ?\r", b"%1POWR 1\r", b"%1POWR 0\r"}
