"""Test UI configuration through Home Assistant's flow manager."""

from unittest.mock import patch

import probatio
import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv

from custom_components.xgimi_titan_pjlink.const import DOMAIN
from custom_components.xgimi_titan_pjlink.pjlink import (
    AuthenticationRequired,
    PJLinkConnectionError,
    PJLinkProtocolError,
)

_INPUT = {
    "name": "Titan Noir Max",
    "host": "192.0.2.10",
    "port": 4352,
    "scan_interval": 10,
}


async def _start(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pjlink"}
    )


async def test_user_flow(hass, mock_client):
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pjlink"
    assert not result["errors"]
    # Exercise the same serialization used by the configuration UI's HTTP API.
    fields = probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert {field["name"] for field in fields} == set(_INPUT)
    with patch(
        "custom_components.xgimi_titan_pjlink.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Titan Noir Max"
    assert result["data"] == {**_INPUT, "control_mode": "pjlink"}
    mock_client.get_power.assert_awaited_once()
    mock_client.set_power.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (AuthenticationRequired("authentication required"), "auth_required"),
        (PJLinkConnectionError("timeout"), "cannot_connect"),
        (PJLinkProtocolError("malformed response"), "cannot_connect"),
    ],
)
async def test_connection_errors_allow_retry(hass, mock_client, error, reason):
    mock_client.get_power.side_effect = error
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    mock_client.get_power.side_effect = None
    with patch(
        "custom_components.xgimi_titan_pjlink.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_endpoint(hass, config_entry, mock_client):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_client.get_power.assert_not_awaited()


async def test_multiple_projectors_and_hostname_normalization(
    hass, config_entry, mock_client
):
    with patch(
        "custom_components.xgimi_titan_pjlink.async_setup_entry", return_value=True
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**_INPUT, "host": " Titan.Local. ", "name": " Second Titan "},
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["host"] == "titan.local"
    assert result["title"] == "Second Titan"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", 0),
        ("port", 65536),
        ("scan_interval", 0),
        ("scan_interval", 3601),
        ("name", " "),
        ("host", "."),
        ("host", " "),
        ("host", "http://192.0.2.10"),
    ],
)
async def test_form_validates_input(hass, mock_client, field, value):
    result = await _start(hass)
    with pytest.raises(probatio.Invalid):
        result["data_schema"]({**_INPUT, field: value})
    mock_client.get_power.assert_not_awaited()
