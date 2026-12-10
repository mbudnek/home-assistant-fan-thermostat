"""Tests for the Fan Thermostat config flow."""

from unittest.mock import patch

from fan_thermostat.const import DOMAIN
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry


async def test_full_flow(
    hass: HomeAssistant,
) -> None:
    """Test the full config flow."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ) as mock_setup:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "Test Fan Thermostat",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": ["fan.test_fan"],
                "motion_sensors": ["binary_sensor.test_motion"],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Test Fan Thermostat"
    assert result2["data"]["name"] == "Test Fan Thermostat"
    assert result2["data"]["temperature_sensors"] == ["sensor.test_temp"]
    assert result2["data"]["fan_controllers"] == ["fan.test_fan"]
    assert result2["data"]["motion_sensors"] == ["binary_sensor.test_motion"]

    # The created entry's unique ID is derived from the name
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "Test Fan Thermostat"

    # Verify setup_entry was called
    assert mock_setup.call_count == 1


async def test_full_flow_with_switches(
    hass: HomeAssistant,
) -> None:
    """Test the full config flow with switches but no fan controllers."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "Switch Only Thermostat",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": [],
                "motion_sensors": [],
                "switches": ["switch.test_switch"],
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"]["switches"] == ["switch.test_switch"]

    # The created entry's unique ID is derived from the name
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "Switch Only Thermostat"


async def test_full_flow_default_values(
    hass: HomeAssistant,
) -> None:
    """Test that default values are applied correctly.

    Timer defaults (retrigger_time, motion_timeout, manual_override_time)
    are no longer stored in config entry data since they moved to number entities.
    The climate entity reads them with .get() and falls back to const defaults.
    """
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "Default Values Thermostat",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": ["fan.test_fan"],
                "motion_sensors": [],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY

    # The created entry's unique ID is derived from the name
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "Default Values Thermostat"


async def test_duplicate_name_abort(
    hass: HomeAssistant,
) -> None:
    """Test that duplicate names are aborted."""
    # First, set up an existing entry whose unique ID (the name) matches.
    existing = MockConfigEntry(
        domain=DOMAIN,
        title="Test Fan Thermostat",
        data={
            "name": "Test Fan Thermostat",
            "temperature_sensors": ["sensor.test_temp"],
            "fan_controllers": ["fan.test_fan"],
            "motion_sensors": [],
            "switches": [],
        },
        unique_id="Test Fan Thermostat",
    )
    existing.add_to_hass(hass)

    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "Test Fan Thermostat",
            "temperature_sensors": ["sensor.test_temp"],
            "fan_controllers": ["fan.test_fan"],
            "motion_sensors": [],
            "switches": [],
        },
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_no_temp_sensors_error(
    hass: HomeAssistant,
) -> None:
    """Test that missing temperature sensors produces an error and can be recovered."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "No Temp Sensors",
            "temperature_sensors": [],
            "fan_controllers": ["fan.test_fan"],
            "motion_sensors": [],
            "switches": [],
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is not None
    assert result2["errors"]["base"] == "no_temp_sensors"

    # The user fixes the cause and finishes the flow
    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "No Temp Sensors",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": ["fan.test_fan"],
                "motion_sensors": [],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "No Temp Sensors"


async def test_no_fan_or_switch_error(
    hass: HomeAssistant,
) -> None:
    """Test that missing fan controllers and switches produces an error."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "No Fan Or Switch",
            "temperature_sensors": ["sensor.test_temp"],
            "fan_controllers": [],
            "motion_sensors": [],
            "switches": [],
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is not None
    assert result2["errors"]["base"] == "no_fan_or_switch"

    # The user fixes the cause and finishes the flow
    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "No Fan Or Switch",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": ["fan.test_fan"],
                "motion_sensors": [],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "No Fan Or Switch"


async def test_empty_name_error(
    hass: HomeAssistant,
) -> None:
    """Test that an empty name produces an error."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "   ",
            "temperature_sensors": ["sensor.test_temp"],
            "fan_controllers": ["fan.test_fan"],
            "motion_sensors": [],
            "switches": [],
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is not None
    assert result2["errors"]["name"] == "name_required"

    # The user fixes the cause and finishes the flow
    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "Fixed Name",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": ["fan.test_fan"],
                "motion_sensors": [],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "Fixed Name"


async def test_user_step_preserves_submitted_values_on_error(
    hass: HomeAssistant,
) -> None:
    """Test that submitted values are preserved when a validation error re-renders the form."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert _suggested_values(result) == {
        "name": None,
        "temperature_sensors": None,
        "fan_controllers": None,
        "motion_sensors": None,
        "switches": None,
    }

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "Bedroom Fan",
            "temperature_sensors": [],
            "fan_controllers": ["fan.test_fan"],
            "motion_sensors": ["binary_sensor.test_motion"],
            "switches": [],
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is not None
    assert result2["errors"]["base"] == "no_temp_sensors"
    assert _suggested_values(result2) == {
        "name": "Bedroom Fan",
        "temperature_sensors": [],
        "fan_controllers": ["fan.test_fan"],
        "motion_sensors": ["binary_sensor.test_motion"],
        "switches": [],
    }


async def test_name_is_stripped(
    hass: HomeAssistant,
) -> None:
    """Test that the name is stripped of surrounding whitespace."""
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "custom_components.fan_thermostat.climate.async_setup_entry",
        return_value=True,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "  Padded Name  ",
                "temperature_sensors": ["sensor.test_temp"],
                "fan_controllers": ["fan.test_fan"],
                "motion_sensors": [],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Padded Name"
    assert result2["data"]["name"] == "Padded Name"


def _reconfigure_entry() -> MockConfigEntry:
    """Create a mock config entry for reconfigure flow tests."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom Fan Thermostat",
        data={
            "name": "Bedroom Fan Thermostat",
            "temperature_sensors": ["sensor.bedroom_temp"],
            "fan_controllers": ["fan.bedroom_fan"],
            "motion_sensors": ["binary_sensor.bedroom_motion"],
            "switches": [],
        },
        unique_id="bedroom_fan_thermostat",
    )


async def _start_reconfigure_flow(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigFlowResult:
    """Start a reconfigure flow for the given entry."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )


def _suggested_values(result: ConfigFlowResult) -> dict:
    """Return the suggested values of the form fields."""
    schema = result["data_schema"]
    assert schema is not None
    return {str(key): (key.description or {}).get("suggested_value") for key in schema.schema}


async def test_reconfigure_form_prefills_current_values(
    hass: HomeAssistant,
) -> None:
    """Test that the reconfigure form shows the current device lists."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _suggested_values(result) == {
        "temperature_sensors": ["sensor.bedroom_temp"],
        "fan_controllers": ["fan.bedroom_fan"],
        "motion_sensors": ["binary_sensor.bedroom_motion"],
        "switches": [],
    }


async def test_reconfigure_updates_entry_and_reloads(
    hass: HomeAssistant,
) -> None:
    """Test that reconfiguring updates the device lists while keeping the name."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)
    assert result["step_id"] == "reconfigure"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "temperature_sensors": ["sensor.living_room_temp"],
            "fan_controllers": [],
            "motion_sensors": [],
            "switches": ["switch.living_room_switch"],
        },
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"

    # The device lists are replaced; the name (and title/unique ID) are kept.
    assert entry.data == {
        "name": "Bedroom Fan Thermostat",
        "temperature_sensors": ["sensor.living_room_temp"],
        "fan_controllers": [],
        "motion_sensors": [],
        "switches": ["switch.living_room_switch"],
    }
    assert entry.title == "Bedroom Fan Thermostat"
    assert entry.unique_id == "bedroom_fan_thermostat"


async def test_reconfigure_keeps_name_and_unique_id(
    hass: HomeAssistant,
) -> None:
    """Test that the name is not part of the reconfigure form."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert "name" not in _suggested_values(result)


async def test_reconfigure_no_temp_sensors_error(
    hass: HomeAssistant,
) -> None:
    """Test that missing temperature sensors produces an error."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "temperature_sensors": [],
            "fan_controllers": ["fan.bedroom_fan"],
            "motion_sensors": ["binary_sensor.bedroom_motion"],
            "switches": [],
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is not None
    assert result2["errors"]["base"] == "no_temp_sensors"

    # The user fixes the cause and finishes the flow
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "temperature_sensors": ["sensor.bedroom_temp"],
            "fan_controllers": ["fan.bedroom_fan"],
            "motion_sensors": ["binary_sensor.bedroom_motion"],
            "switches": [],
        },
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"


async def test_reconfigure_no_fan_or_switch_error(
    hass: HomeAssistant,
) -> None:
    """Test that missing fan controllers and switches produces an error."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "temperature_sensors": ["sensor.bedroom_temp"],
            "fan_controllers": [],
            "motion_sensors": [],
            "switches": [],
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is not None
    assert result2["errors"]["base"] == "no_fan_or_switch"

    # The user fixes the cause and finishes the flow (identical lists,
    # so the abort does not schedule a reload)
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "temperature_sensors": ["sensor.bedroom_temp"],
            "fan_controllers": ["fan.bedroom_fan"],
            "motion_sensors": ["binary_sensor.bedroom_motion"],
            "switches": [],
        },
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"


async def test_reconfigure_identical_lists_skip_reload(
    hass: HomeAssistant,
) -> None:
    """Test that an unchanged reconfiguration does not schedule a reload."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)
    assert result["step_id"] == "reconfigure"

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_schedule:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "temperature_sensors": ["sensor.bedroom_temp"],
                "fan_controllers": ["fan.bedroom_fan"],
                "motion_sensors": ["binary_sensor.bedroom_motion"],
                "switches": [],
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    mock_schedule.assert_not_called()


async def test_reconfigure_changed_lists_schedule_reload(
    hass: HomeAssistant,
) -> None:
    """Test that a changed reconfiguration schedules a reload."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, entry)
    assert result["step_id"] == "reconfigure"

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_schedule:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "temperature_sensors": ["sensor.bedroom_temp"],
                "fan_controllers": [],
                "motion_sensors": [],
                "switches": ["switch.bedroom_switch"],
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    mock_schedule.assert_called_once_with(entry.entry_id)
