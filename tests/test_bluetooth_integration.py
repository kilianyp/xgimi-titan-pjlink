"""Run the Bluetooth mode through Home Assistant configuration and entities."""

import json
from unittest.mock import patch

import probatio
import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.xgimi_titan_pjlink.bluetooth.dbus import ProbeError
from custom_components.xgimi_titan_pjlink.const import DOMAIN
from custom_components.xgimi_titan_pjlink.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .fake_bluez import ADAPTER_ADDRESS, PROJECTOR, FakeBlueZ

INPUT = {
    "name": "Titan Bluetooth test",
    "projector_address": PROJECTOR,
    "adapter": "hci0",
}


@pytest.fixture
async def bluetooth_entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, title=INPUT["name"], data={**INPUT, "control_mode": "bluetooth"}
    )
    entry.add_to_hass(hass)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.fixture
def bluez():
    bus = FakeBlueZ()
    with patch(
        "custom_components.xgimi_titan_pjlink.bluetooth.probe.BlueZBus",
        return_value=bus,
    ):
        yield bus


async def _form(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert set(result["menu_options"]) == {"pjlink", "bluetooth"}
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "bluetooth"}
    )


async def test_bluetooth_setup_flow(hass, bluez):
    result = await _form(hass)
    assert result["step_id"] == "bluetooth"
    fields = probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert {field["name"] for field in fields} == set(INPUT)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data["control_mode"] == "bluetooth"
    assert entry.data["adapter_address"] == ADAPTER_ADDRESS
    assert not entry.supports_options
    assert len(bluez.exported) == 0  # Setup never starts advertising.
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("projector_address", "bad"),
        ("adapter", "hci-1"),
        ("adapter", "/org/bluez/hci0"),
        ("name", " "),
    ],
)
async def test_invalid_bluetooth_input(hass, field, value):
    result = await _form(hass)
    with pytest.raises(probatio.Invalid):
        result["data_schema"]({**INPUT, field: value})


async def test_duplicate_bluetooth_entry(hass, bluetooth_entry):
    result = await _form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_buttons_status_diagnostics_and_reload(hass, bluetooth_entry, bluez):
    entry = bluetooth_entry
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    status = "sensor.titan_bluetooth_test_test_status"
    readiness = "binary_sensor.titan_bluetooth_test_hid_ready"
    start = "button.titan_bluetooth_test_start_test"
    stop = "button.titan_bluetooth_test_stop_test"
    assert hass.states.get(status).state == "idle"
    assert hass.states.get(readiness).state == "off"
    assert not hass.states.async_entity_ids("switch")
    await hass.services.async_call(
        "button", "press", {"entity_id": start}, blocking=True
    )
    assert hass.states.get(status).state == "advertising"
    diagnostic = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diagnostic)
    assert PROJECTOR not in text and ADAPTER_ADDRESS not in text
    assert INPUT["name"] not in text
    assert diagnostic["bluetooth_test"]["gatt_registered"]
    assert diagnostic["bluetooth_test"]["power_commands_available"] is False
    await hass.services.async_call(
        "button", "press", {"entity_id": stop}, blocking=True
    )
    assert hass.states.get(status).state == "stopped"
    assert not bluez.exported
    await hass.services.async_call(
        "button", "press", {"entity_id": start}, blocking=True
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert not bluez.exported
    assert hass.states.get(status).state == "idle"


async def test_no_dbus_still_loads_diagnostic_entities(hass, bluetooth_entry, bluez):
    bluez.failures["connect"] = ProbeError("No system D-Bus")
    assert await hass.config_entries.async_setup(bluetooth_entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_entry.state is ConfigEntryState.LOADED
    assert (
        hass.states.get("sensor.titan_bluetooth_test_test_status").state
        == "adapter_unavailable"
    )
    diagnostics = await async_get_config_entry_diagnostics(hass, bluetooth_entry)
    assert "No system D-Bus" in diagnostics["bluetooth_test"]["last_error"]
    with pytest.raises(HomeAssistantError, match="No system D-Bus"):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.titan_bluetooth_test_start_test"},
            blocking=True,
        )


async def test_pjlink_diagnostics_redact_host(hass, config_entry, mock_client):
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    result = await async_get_config_entry_diagnostics(hass, config_entry)
    assert result["power_state"] == "STANDBY"
    assert config_entry.data["host"] not in json.dumps(result)
    assert config_entry.title not in json.dumps(result)


async def test_home_assistant_stop_removes_test_objects(hass, bluetooth_entry, bluez):
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP

    assert await hass.config_entries.async_setup(bluetooth_entry.entry_id)
    await hass.async_block_till_done()
    await bluetooth_entry.runtime_data.async_start()
    assert bluez.exported
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert not bluez.exported
    assert bluetooth_entry.runtime_data.backend.data["state"] == "stopped"


@pytest.mark.parametrize("action", ["reload", "unload", "shutdown"])
async def test_pending_bond_disposed_on_entry_lifecycle(
    hass, bluetooth_entry, bluez, action
):
    import asyncio

    from homeassistant.const import EVENT_HOMEASSISTANT_STOP

    from .fake_bluez import DEVICE_PATH

    assert await hass.config_entries.async_setup(bluetooth_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = bluetooth_entry.runtime_data
    await coordinator.async_start()
    bluez.pair_gate = asyncio.Event()
    bluez.emit_device(Connected=True)
    await asyncio.sleep(0)
    assert bluez.pair_pending
    if action == "shutdown":
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    elif action == "reload":
        assert await hass.config_entries.async_reload(bluetooth_entry.entry_id)
    else:
        assert await hass.config_entries.async_unload(bluetooth_entry.entry_id)
    await hass.async_block_till_done()
    assert not bluez.pair_pending and not bluez.exported
    assert coordinator.backend.data["bonding_status"] == "cancelled"
    assert coordinator.backend.data["pairing_settings_restored"]
    assert any(call[0] == "pair" and call[1] == DEVICE_PATH for call in bluez.calls)


async def test_manual_navigation_button_and_diagnostics(hass, bluetooth_entry, bluez):
    from dbus_fast import Variant

    from .fake_bluez import DEVICE_PATH

    assert await hass.config_entries.async_setup(bluetooth_entry.entry_id)
    await hass.async_block_till_done()
    entity = "button.titan_bluetooth_test_test_down_arrow"
    with pytest.raises(HomeAssistantError, match="Start a test"):
        await hass.services.async_call(
            "button", "press", {"entity_id": entity}, blocking=True
        )
    coordinator = bluetooth_entry.runtime_data
    await coordinator.async_start()
    bluez.emit_device(Connected=True, Paired=True, Bonded=True, ServicesResolved=True)
    keyboard = coordinator.backend._application.keyboard
    keyboard.ReadValue({"device": Variant("o", DEVICE_PATH)})
    keyboard.StartNotify()
    coordinator.backend._application.consumer.StartNotify()
    with patch.object(keyboard, "emit_properties_changed") as emitted:
        await hass.services.async_call(
            "button", "press", {"entity_id": entity}, blocking=True
        )
    assert [call.args[0]["Value"] for call in emitted.call_args_list] == [
        bytes.fromhex("0000510000000000"),
        bytes(8),
    ]
    await coordinator.async_stop()
    data = (await async_get_config_entry_diagnostics(hass, bluetooth_entry))[
        "bluetooth_test"
    ]
    assert data["navigation_test"]["result"] == "queued"
    assert data["last_active_observation"]["hid_ready"]
    assert data["hid_ready"] is False
    assert data["end_reason"] == "stopped"
