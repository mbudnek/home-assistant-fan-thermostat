"""Tests for the Fan Thermostat climate platform."""

import math
from datetime import timedelta

import pytest
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import (
    EVENT_STATE_CHANGED,
    Event,
    EventStateChangedData,
    HomeAssistant,
    ServiceCall,
    State,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)

from custom_components.fan_thermostat.const import DOMAIN, STARTUP_GRACE_SECONDS

from . import set_number_value, setup_integration


async def _advance_past_startup_window(hass: HomeAssistant) -> None:
    """Fire time forward past the startup grace window so external-change detection resumes."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=STARTUP_GRACE_SECONDS + 1))
    await hass.async_block_till_done()


async def test_climate_entity_exists(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the climate entity is created."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == HVACMode.FAN_ONLY

    # Check entity registry
    entity_entry = entity_registry.async_get("climate.bedroom_fan_thermostat")
    assert entity_entry is not None
    assert entity_entry.unique_id == "bedroom_fan_thermostat_climate"


async def test_climate_initial_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the initial state of the climate entity."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == HVACMode.FAN_ONLY
    # hvac_action is IDLE because temp sensor not set yet, so percentage=0 and mode=FAN_ONLY
    assert climate_state.attributes["hvac_action"] == HVACAction.IDLE
    assert climate_state.attributes["target_temp_low"] == 72.0
    assert climate_state.attributes["target_temp_high"] == 78.0


async def test_set_hvac_mode_fan_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting HVAC mode to fan_only."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {
            ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat",
            ATTR_HVAC_MODE: HVACMode.FAN_ONLY,
        },
        blocking=True,
    )

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == HVACMode.FAN_ONLY


async def test_set_hvac_mode_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting HVAC mode to off disables the thermostat (fans untouched).

    HVAC mode OFF means the thermostat is off, not the fans: no fan commands
    are issued and the physical fans stay exactly as the user left them.
    """
    await setup_integration(hass, mock_config_entry)

    # Set a temperature that would normally turn the fan on (above target_high=78)
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat",
            "target_temp_low": 70.0,
            "target_temp_high": 80.0,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Now turn off
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {
            ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat",
            ATTR_HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == HVACMode.OFF
    assert climate_state.attributes["hvac_action"] == HVACAction.OFF


async def test_set_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the target temperature range."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    # Set both low and high temperatures
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat",
            "target_temp_low": 70.0,
            "target_temp_high": 80.0,
        },
        blocking=True,
    )

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["target_temp_low"] == 70.0
    assert climate_state.attributes["target_temp_high"] == 80.0


async def test_temperature_above_target_turns_on_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the fan turns on when temperature exceeds target_low."""
    await setup_integration(hass, mock_config_entry)

    # Set a temperature between target_low and target_high (72-78 range)
    hass.states.async_set("sensor.bedroom_temp", "75.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    # Temp 75, target_low 72, target_high 78 (range=6) -> ((75-72)/6)*100 = 50%
    assert climate_state.attributes.get("percentage") == 50


async def test_temperature_at_target_low_turns_off_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the fan turns off when temperature equals target_temp_low."""
    await setup_integration(hass, mock_config_entry)

    # Set temperature to exactly target_temp_low
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_temperature_below_target_turns_off_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the fan turns off when temperature is below target_temp_low."""
    await setup_integration(hass, mock_config_entry)

    # Set temperature below target_temp_low
    hass.states.async_set("sensor.bedroom_temp", "70.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_temperature_step_calculates_speed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that temperature step correctly calculates fan speed."""
    await setup_integration(hass, mock_config_entry)

    # target_low is 72, target_high is 78 (range=6)
    # Temperature 74 (2 above target_low) -> ((74-72)/6)*100 = 33%
    hass.states.async_set("sensor.bedroom_temp", "74.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 33

    # Temperature 78 (at target_high) -> clamped to 100%
    hass.states.async_set("sensor.bedroom_temp", "78.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_multiple_temperature_sensors_max_by_default(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """Test that multiple temperature sensors are combined with max by default."""
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    # Set two temperatures: 73 and 74 -> max 74 (above target_temp_low=72)
    hass.states.async_set("sensor.living_room_temp_1", "73.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "74.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.living_room_fan_thermostat")
    assert climate_state is not None
    # Max is 74, target_low=72, target_high=78 (range=6) -> ((74-72)/6)*100 = 33.3 -> 33
    assert climate_state.attributes.get("percentage") == 33

    # Now set to 74 and 78 -> max 78 (at target_high) -> 100%
    hass.states.async_set("sensor.living_room_temp_1", "74.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "78.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.living_room_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_multiple_temperature_sensors_avg(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """Test that the temperature aggregation can be set to average."""
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.living_room_fan_thermostat_temperature_operation", "option": "avg"},
        blocking=True,
    )
    await hass.async_block_till_done()

    hass.states.async_set("sensor.living_room_temp_1", "69.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "71.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.living_room_fan_thermostat")
    assert climate_state is not None
    # Average is 70, which is below target_low=72, so the fan is off
    assert climate_state.attributes.get("percentage") is None

    hass.states.async_set("sensor.living_room_temp_1", "74.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "78.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.living_room_fan_thermostat")
    assert climate_state is not None
    # Average is 76, target_low is 72, target_high is 78 (range=6) -> ((76-72)/6)*100 = 66.7 -> 67
    assert climate_state.attributes.get("percentage") == 67


async def test_multiple_temperature_sensors_min_and_select_entity(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """Test the min aggregation and the select entity that drives it."""
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    select_state = hass.states.get("select.living_room_fan_thermostat_temperature_operation")
    assert select_state is not None
    assert select_state.state == "max"
    assert select_state.attributes.get("options") == ["min", "max", "avg"]

    hass.states.async_set("sensor.living_room_temp_1", "74.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "78.0", {"device_class": "temperature"})

    # max (default) -> 78 -> 100%
    climate_state = hass.states.get("climate.living_room_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Switch to min via the select entity -> 74 -> ((74-72)/6)*100 = 33.3 -> 33
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.living_room_fan_thermostat_temperature_operation", "option": "min"},
        blocking=True,
    )
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.living_room_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 33


async def test_motion_sensor_turns_fan_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that motion sensors turn the fan off after the motion timeout."""
    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 300)

    # Set temperature above setpoint
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})

    # Fan should be on
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion sensor becomes inactive: the fan stays on until the timeout elapses
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # After the motion timeout (300s) elapses, the fan turns off
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=301))
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_motion_sensor_turns_fan_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that motion sensors turn the fan back on when active."""
    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 300)

    # Set temperature above setpoint
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})

    # Motion sensor becomes inactive: the fan stays on for the motion timeout
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion sensor becomes active again
    hass.states.async_set("binary_sensor.bedroom_motion", "active", {"device_class": "motion"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_manual_override_switch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the manual override switch."""
    await setup_integration(hass, mock_config_entry)

    # Set temperature above setpoint
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Turn on manual override
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: "switch.bedroom_fan_thermostat_manual_override"},
        blocking=True,
    )

    # Climate entity should now be in manual override mode
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100  # Should not change

    # Turn off manual override
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: "switch.bedroom_fan_thermostat_manual_override"},
        blocking=True,
    )

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_manual_override_exit_turns_off_fan_when_fan_is_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Exiting manual override turns the physically-on fan off.

    Regression test: the exit path must recalculate the desired speed and
    command it - a fan the user turned on manually is off when the override
    is cleared, even though the thermostat never tracked the physical speed.
    """
    recorded = []

    async def _handle_turn_off(call: ServiceCall) -> None:
        recorded.append(("turn_off", call.data.get("entity_id")))

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("percentage")))

    hass.services.async_register("fan", "turn_off", _handle_turn_off)
    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    # Low temperature: thermostat keeps the fan off
    hass.states.async_set("sensor.bedroom_temp", "70.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    # User turns the physical fan on (external change)
    await _advance_past_startup_window(hass)
    hass.states.async_set("fan.bedroom_fan", "on", {"percentage": 100})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_ON

    # Manual override is turned off: the thermostat resumes automatic control
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: "switch.bedroom_fan_thermostat_manual_override"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert ("turn_off", "fan.bedroom_fan") in recorded
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_manual_override_exit_changes_fan_speed_when_fan_is_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Exiting manual override applies the recalculated speed to a physically-on fan.

    The desired speed is recalculated on every pass, so the physical speed the
    user set manually is overwritten by the temperature-derived one.
    """
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(call.data.get("percentage"))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    # Temp 75 -> thermostat wants 50%
    hass.states.async_set("sensor.bedroom_temp", "75.0", {"device_class": "temperature"})
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 50

    # User manually sets the fan to 100% (external change)
    await _advance_past_startup_window(hass)
    hass.states.async_set("fan.bedroom_fan", "on", {"percentage": 100})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: "switch.bedroom_fan_thermostat_manual_override"},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Thermostat resumes control: the desired speed (50%) is applied
    assert recorded and recorded[-1] == 50
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 50


async def test_manual_override_exit_turns_fan_on_when_fan_is_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Exiting manual override turns the physically-off fan back on.

    Same principle: the desired speed is recalculated on exit, so a fan the
    user turned off manually comes back on when the override is cleared.
    """
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(call.data.get("percentage"))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    # Temp 85 -> thermostat wants 100%
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    # User manually turns the fan off (external change)
    await _advance_past_startup_window(hass)
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: "switch.bedroom_fan_thermostat_manual_override"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert 100 in recorded
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_manual_override_exit_links_fan_context_to_switch_context(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The resumed control pass parents its fan rows to the override-exit event.

    The fan state-change events carry a marker pass context whose parent is the
    context of the switch state write (the event that cleared the override), so
    the Activity details trace links the fan changes to that event - the user's
    action in the manual-toggle case.
    """
    from custom_components.fan_thermostat.climate import _ControlPassContext

    fan_contexts = []

    def _listener(event: Event[EventStateChangedData]) -> None:
        if event.data.get("entity_id") == "fan.bedroom_fan":
            fan_contexts.append(event.context)

    async def _handle_set_percentage(call: ServiceCall) -> None:
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)
    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    # Temp above setpoint: thermostat wants 100%
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    await _advance_past_startup_window(hass)
    # User manually turns the fan off (external change) -> manual override
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_ON
    fan_contexts.clear()

    # User turns the override off: the resumed pass issues the fan command
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: "switch.bedroom_fan_thermostat_manual_override"},
        blocking=True,
    )
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF
    assert switch_state.context is not None

    assert fan_contexts
    assert all(isinstance(ctx, _ControlPassContext) for ctx in fan_contexts)
    assert all(ctx.parent_id == switch_state.context.id for ctx in fan_contexts)


async def test_manual_override_auto_clear_exit_produces_fresh_context(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The auto-clear timer exits with a fresh, unparented pass.

    By the time the timer fires, the switch's enter-time context is stale
    (older than the write-time staleness window), so the state write drops
    it and the resumed pass falls back to a fresh context - the timer is not
    a user action and must not be attributed to the override's origin.
    """
    import time as time_module
    from unittest.mock import patch

    import homeassistant.helpers.entity as entity_module

    from custom_components.fan_thermostat.climate import _ControlPassContext

    fan_contexts = []

    def _listener(event: Event[EventStateChangedData]) -> None:
        if event.data.get("entity_id") == "fan.bedroom_fan":
            fan_contexts.append(event.context)

    async def _handle_set_percentage(call: ServiceCall) -> None:
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)
    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 60)

    # Temp above setpoint: thermostat wants 100%
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    await _advance_past_startup_window(hass)
    # User manually turns the fan off (external change) -> manual override
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0})
    await hass.async_block_till_done()
    switch_state_mid = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state_mid is not None
    assert switch_state_mid.state == STATE_ON
    enter_context_id = switch_state_mid.context.id

    fan_contexts.clear()

    # Simulate the elapsed time between the override enter and the timer fire:
    # patch the write-time clock forward so the staleness guard drops the
    # enter-time context, exactly as it does in production after the
    # configured delay has passed.
    real_time = time_module.time()
    with patch.object(entity_module, "timer", lambda: real_time + 60):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF
    # The stale enter-time context was dropped at write time - the row carries
    # the state store's auto-generated context, not the override-enter context
    assert switch_state.context is not None
    assert switch_state.context.id != enter_context_id

    assert fan_contexts
    assert all(isinstance(ctx, _ControlPassContext) for ctx in fan_contexts)
    assert all(ctx.parent_id is None for ctx in fan_contexts)


async def test_turn_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning the climate entity on."""
    # Set a temperature so the desired speed is known
    hass.states.async_set("sensor.bedroom_temp", "83.0", {"device_class": "temperature"})

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat"},
        blocking=True,
    )

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_turn_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning the climate entity off."""
    await setup_integration(hass, mock_config_entry)

    # Set temperature above setpoint
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat"},
        blocking=True,
    )

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None
    assert climate_state.state == HVACMode.OFF


async def test_switches_controlled(
    hass: HomeAssistant,
    mock_config_entry_with_switches: MockConfigEntry,
) -> None:
    """Test that switches are controlled when fans would be controlled."""
    hass.states.async_set("sensor.box_fan_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry_with_switches)

    # Verify climate entity exists and is in FAN_ONLY mode
    climate_state = hass.states.get("climate.box_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == HVACMode.FAN_ONLY

    # Set temperature above target_high (78.0) so the fan should turn on at 100%
    hass.states.async_set("sensor.box_fan_temp", "85.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.box_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Now turn off via climate service
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "climate.box_fan_thermostat"},
        blocking=True,
    )

    climate_state = hass.states.get("climate.box_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_single_speed_fan(
    hass: HomeAssistant,
    mock_config_entry_single_speed: MockConfigEntry,
) -> None:
    """Test that a single-speed fan always turns on when needed."""
    await setup_integration(hass, mock_config_entry_single_speed)

    # Set temperature above setpoint
    hass.states.async_set("sensor.single_speed_temp", "85.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.single_speed_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100
    assert climate_state.attributes["percentage"] == 100


async def test_climate_entity_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the climate entity reports availability correctly."""
    # Set initial sensor states so they're "seen" by the entity
    hass.states.async_set("sensor.bedroom_temp", "78.0", {"device_class": "temperature"})
    hass.states.async_set("fan.bedroom_fan", "on", {"supported_features": 1})

    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    # Entity should be available because sensor.bedroom_temp exists and is not unavailable
    assert climate_state.attributes.get("availability") != "unavailable" or climate_state.state != "unavailable"

    # Make all configured inputs unavailable
    hass.states.async_set("sensor.bedroom_temp", "unavailable", {"device_class": "temperature"})
    hass.states.async_set("fan.bedroom_fan", "unavailable", {"supported_features": 1})
    hass.states.async_set("binary_sensor.bedroom_motion", "unavailable")

    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    # Entity should now be unavailable because all configured inputs are unavailable
    assert climate_state.state == "unavailable"


async def test_climate_entity_available_unknown_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the climate entity is unavailable when all inputs report unknown."""
    # Report "unknown" states for every configured input
    hass.states.async_set("sensor.bedroom_temp", "unknown", {"device_class": "temperature"})
    hass.states.async_set("fan.bedroom_fan", "unknown", {"supported_features": 1})
    hass.states.async_set("binary_sensor.bedroom_motion", "unknown")

    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == "unavailable"


async def test_climate_entity_available_never_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the climate entity is unavailable when inputs were never reported."""
    # No states seeded: every configured input is referenced but never reported.
    # The autouse fixture seeds the motion sensor as "active"; remove it so the
    # "never reported" premise holds for every configured input.
    hass.states.async_remove("binary_sensor.bedroom_motion")
    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == "unavailable"


async def test_climate_entity_available_motion_input_counts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a motion sensor alone counts as a usable input for availability."""
    # Temperature and fan inputs are dead, but the motion sensor is healthy
    # (the autouse fixture seeds it as "active"): the entity is available.
    hass.states.async_set("sensor.bedroom_temp", "unavailable", {"device_class": "temperature"})
    hass.states.async_set("fan.bedroom_fan", "unavailable", {"supported_features": 1})

    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state != "unavailable"


async def test_climate_hvac_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the climate entity reports the correct HVAC action."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    # Initially, no temperature set yet, mode=FAN_ONLY so action is IDLE (not OFF since we're not in OFF mode)
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["hvac_action"] == HVACAction.IDLE

    # Set temperature above target_high (78.0) -> fan runs at 100%, action is FAN
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["hvac_action"] == HVACAction.FAN

    # Set temperature at target_high (78.0) -> fan still runs at 100%, action is FAN
    hass.states.async_set("sensor.bedroom_temp", "78.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["hvac_action"] == HVACAction.FAN

    # Set temperature below target_low (72.0) -> fan off, action is IDLE
    hass.states.async_set("sensor.bedroom_temp", "70.0", {"device_class": "temperature"})

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["hvac_action"] == HVACAction.IDLE


async def test_fan_service_calls_are_made(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that fan controllers receive set_percentage service calls."""
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("entity_id"), call.data.get("percentage")))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)

    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    assert ("set_percentage", "fan.bedroom_fan", 100) in recorded


async def test_retrigger_time_blocks_fan_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that retrigger time blocks the fan from restarting after the motion timeout."""
    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 300)
    await set_number_value(hass, "number.bedroom_fan_thermostat_retrigger_time", 300)

    # Set temperature above setpoint: fan at 100%
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion stops
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})
    await hass.async_block_till_done()

    # Stay-on window: fan still on
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion timeout elapses: fans off, retrigger lockout starts
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=301))
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # Motion re-detected during the retrigger window: fan still off
    hass.states.async_set("binary_sensor.bedroom_motion", "active", {"device_class": "motion"})
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # Retrigger window elapses: fan turns back on
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=302))
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_retrigger_time_blocks_fan_restart_without_motion_sensors(
    hass: HomeAssistant,
    mock_config_entry_no_motion: MockConfigEntry,
) -> None:
    """Test that retrigger time blocks a temperature-driven fan restart (no motion sensors)."""
    await setup_integration(hass, mock_config_entry_no_motion)
    await set_number_value(hass, "number.office_fan_thermostat_retrigger_time", 60)

    # Above the low setpoint: fan runs (75 -> (75-72)/(78-72) = 50%)
    hass.states.async_set("sensor.office_temp", "75.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.office_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 50

    # Temperature drops below the low setpoint: fans turn off, retrigger window starts
    hass.states.async_set("sensor.office_temp", "65.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.office_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # Temperature rises back above the low setpoint inside the retrigger window:
    # the fan must stay off
    hass.states.async_set("sensor.office_temp", "75.0", {"device_class": "temperature"})
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.office_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # Retrigger window elapses (60s): the fan turns back on
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.office_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 50


async def test_restore_unavailable_state_does_not_crash(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an unavailable last state is restored as FAN_ONLY instead of crashing."""
    mock_restore_cache(hass, [State("climate.bedroom_fan_thermostat", "unavailable")])

    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.state == HVACMode.FAN_ONLY


async def test_external_change_enters_manual_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that external fan/switch changes trigger manual override; self-initiated changes do not."""

    async def _handle_set_percentage(call: ServiceCall) -> None:
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    # Temperature event: thermostat drives the fan itself (self-initiated)
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    # Self-initiated change must NOT trigger manual override
    assert switch_state.state == STATE_OFF

    # External change to the fan drives the thermostat into manual override
    await _advance_past_startup_window(hass)
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_ON


async def test_wall_switch_off_riding_self_context_enters_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A wall-switch-driven fan off event that carries the thermostat's context enters override.

    Regression test for the reproduced incident: HA attaches the context of an
    entity's most recent service call to every state write that entity performs
    for five seconds (CONTEXT_RECENT_TIME_SECONDS), so the wall switch turning
    the fan off rides the thermostat's marker context. The marker type alone
    must not be treated as proof of causality: the reported state (off) disagrees
    with the desired state (a positive speed), so the change is external and
    must enter manual override.
    """
    from custom_components.fan_thermostat.climate import _ControlPassContext

    captured_contexts: list[object] = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        captured_contexts.append(call.context)
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    # Temperature event: thermostat drives the fan itself (self-initiated echo)
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    # Self-initiated change must NOT trigger manual override
    assert switch_state.state == STATE_OFF

    assert captured_contexts
    marker_ctx = captured_contexts[0]
    assert isinstance(marker_ctx, _ControlPassContext)

    # The wall switch turns the fan off; the state write rides the marker context
    await _advance_past_startup_window(hass)
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0}, context=marker_ctx)
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    # An external change riding our context must still trigger manual override
    assert switch_state.state == STATE_ON


async def test_stepped_fan_echo_of_own_command_is_suppressed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A stepped fan reporting its quantized speed does not trigger manual override.

    The thermostat commands 25% but the 3-speed fan reports 33 for anything in
    1-33. With the percentage_step attribute present, the comparison snaps both
    sides onto the fan's grid, so the echo of the thermostat's own command is
    recognized as self-initiated even though 33 != 25. The check runs outside
    the startup window, so only the marker-type + band-match conjunction can
    suppress it.
    """
    step = 100 / 3
    calls: list[int] = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        pct = int(call.data["percentage"])
        level = math.ceil(pct / step) if pct > 0 else 0
        calls.append(pct)
        hass.states.async_set(
            call.data["entity_id"],
            "on" if level > 0 else "off",
            {"percentage": int(level * step), "percentage_step": step},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)
    await _advance_past_startup_window(hass)

    # Temp 73.5 in the 72-78 range -> desired 25% -> the stepped fan reports 33
    hass.states.async_set("sensor.bedroom_temp", "73.5", {"device_class": "temperature"})
    await hass.async_block_till_done()

    assert 25 in calls
    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    # The fan's quantized report (33) matches the desired band (25 -> low)
    assert switch_state.state == STATE_OFF


async def test_stepped_fan_external_speed_change_enters_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A stepped fan changed to a different speed band is an external change."""
    step = 100 / 3

    async def _handle_set_percentage(call: ServiceCall) -> None:
        pct = int(call.data["percentage"])
        level = math.ceil(pct / step) if pct > 0 else 0
        hass.states.async_set(
            call.data["entity_id"],
            "on" if level > 0 else "off",
            {"percentage": int(level * step), "percentage_step": step},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)
    await _advance_past_startup_window(hass)

    # Temp 73.5 -> desired 25% (low band); the fan reports the matching 33
    hass.states.async_set("sensor.bedroom_temp", "73.5", {"device_class": "temperature"})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF

    # The user changes the fan to the medium band: external, different band -> override
    hass.states.async_set("fan.bedroom_fan", "on", {"percentage": 66, "percentage_step": step})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_ON


async def test_startup_boot_report_within_window_is_ignored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A fan/switch boot report (startup, unrequested) must not enter manual override.

    The reported state is deliberately mismatched with the desired state
    (fan reports on while the thermostat wants 0%): the only thing that
    saves the thermostat from manual override here is the startup window.
    """
    await setup_integration(hass, mock_config_entry)

    hass.states.async_set("fan.bedroom_fan", "on", {"percentage": 33})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_report_matching_desired_speed_is_ignored_after_window(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A fan report consistent with the thermostat's desired speed is not an external change."""
    await setup_integration(hass, mock_config_entry)

    # Temp 85 -> thermostat wants 100%
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    await _advance_past_startup_window(hass)

    # The fan reports exactly what the thermostat would command: no override
    hass.states.async_set("fan.bedroom_fan", "on", {"percentage": 100})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_report_matching_desired_off_state_is_ignored_after_window(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An off-at-startup report matching the desired 0% is never an external change."""
    await setup_integration(hass, mock_config_entry)

    await _advance_past_startup_window(hass)

    # No temperature reading -> desired 0%; fan reports off -> consistent
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0})
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_startup_switch_boot_report_within_window_is_ignored(
    hass: HomeAssistant,
    mock_config_entry_with_switches: MockConfigEntry,
) -> None:
    """A switch boot report (startup, unrequested) must not enter manual override."""
    await setup_integration(hass, mock_config_entry_with_switches)

    hass.states.async_set("switch.box_fan_switch", "on")
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.box_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_switch_report_matching_desired_off_state_is_ignored_after_window(
    hass: HomeAssistant,
    mock_config_entry_with_switches: MockConfigEntry,
) -> None:
    """A switch report consistent with the thermostat's desired on/off is not an external change."""
    await setup_integration(hass, mock_config_entry_with_switches)

    await _advance_past_startup_window(hass)

    # No temperature reading -> desired 0% -> desired switch off; switch reports off
    hass.states.async_set("switch.box_fan_switch", "off")
    await hass.async_block_till_done()

    switch_state = hass.states.get("switch.box_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_self_initiated_out_of_order_calls_do_not_enter_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Two queued set_percentage calls complete after a later control pass.

    Regression test for the lost-expectation race: the second call must not
    overwrite the first call's pending expectation, or the first call's
    state-change event would look like an external change and trigger
    manual override.
    """
    import asyncio

    hold = asyncio.Event()

    async def _handle_set_percentage(call: ServiceCall) -> None:
        await hold.wait()
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)

    # First call: 85 -> 100%. The mock suspends, so the service call stays
    # in flight while the second control pass runs.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    # Second call: 75 -> 50% (between 72 and 78). The expectation for the
    # first call must survive this overwrite.
    hass.states.async_set("sensor.bedroom_temp", "75.0", {"device_class": "temperature"})

    hold.set()
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 50

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    # Both self-initiated changes must be ignored, never manual override
    assert switch_state.state == STATE_OFF


async def test_control_pass_shares_one_context_parented_to_triggering_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """One pass context is shared by the service calls and the state write.

    The pass context is parented to the triggering event's context, so the
    Activity details trace can link the sensor event to the fan changes and
    to the thermostat itself (the automation/script convention).
    """
    call_context_ids = []
    sensor_context_ids = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        call_context_ids.append(call.context.id)
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)

    def _listener(event: Event[EventStateChangedData]) -> None:
        if event.data.get("entity_id") == "sensor.bedroom_temp":
            sensor_context_ids.append(event.context.id)

    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)

    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    assert sensor_context_ids
    assert call_context_ids
    pass_context_id = call_context_ids[0]
    assert all(cid == pass_context_id for cid in call_context_ids)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.context is not None
    # The thermostat's own state row carries the same pass context
    assert climate_state.context.id == pass_context_id
    # ...and the pass context is parented to the triggering event's context,
    # so the trace links the sensor to the fan/thermostat changes
    assert climate_state.context.parent_id == sensor_context_ids[0]


async def test_self_initiated_events_carry_pass_marker_context(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """State-change events from our own service calls carry the marker context.

    The marker subclass is how the thermostat distinguishes self-initiated
    changes from external ones. Replacing it with a plain Context in
    _new_trigger_context makes events fail the isinstance check and enter
    manual override instead.
    """
    from custom_components.fan_thermostat.climate import _ControlPassContext

    event_contexts = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)

    def _listener(event: Event[EventStateChangedData]) -> None:
        if event.data.get("entity_id") == "fan.bedroom_fan":
            event_contexts.append(event.context)

    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)

    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    assert event_contexts
    assert all(isinstance(ctx, _ControlPassContext) for ctx in event_contexts)


async def test_external_change_links_override_switch_state_write_to_external_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An external fan change links the override switch's state write to that event.

    The context attached to the switch's state write is the external event's
    own context (the same provenance the trace uses for the originating
    change, so the chain renders the external change as the cause of the
    visible override transition). It must not be a marker context - the event
    is not self-initiated.
    """
    from custom_components.fan_thermostat.climate import _ControlPassContext

    external_context_ids = []

    def _listener(event: Event[EventStateChangedData]) -> None:
        if event.data.get("entity_id") == "fan.bedroom_fan":
            external_context_ids.append(event.context.id)

    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)
    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)

    # Temperature event: thermostat wants 100%. No fan service handler is
    # registered, so this pass issues no fan state-change events - the only
    # fan event recorded below is the deliberate external change.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    await _advance_past_startup_window(hass)
    # External change: the fan reports off (0%) while the thermostat wants 100%
    hass.states.async_set("fan.bedroom_fan", "off", {"percentage": 0})
    await hass.async_block_till_done()

    assert external_context_ids
    external_context_id = external_context_ids[0]

    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.context is not None
    # The switch's state row carries the external event's own context...
    assert switch_state.context.id == external_context_id
    # ...and it is not a marker context (the event is not ours)
    assert not isinstance(switch_state.context, _ControlPassContext)


async def test_thermostat_state_written_before_fan_commands_fire(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The thermostat state is written before any fan commands fire.

    Regression test for the Activity details trace: the thermostat row must
    be the first row of the pass context, so the fan/switch rows augment with
    the thermostat as the state origin. This requires the write to happen at
    the top of the pass - before the fan service calls are fired.
    """
    seen_state_at_call = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        state = hass.states.get("climate.bedroom_fan_thermostat")
        assert state is not None
        seen_state_at_call.append((state.state, state.attributes.get("percentage")))
        hass.states.async_set(
            call.data["entity_id"],
            "on",
            {"percentage": call.data["percentage"]},
            context=call.context,
        )

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)

    # Temperature 85 -> target range 72-78 -> full speed (100%)
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    assert seen_state_at_call
    # The state is already final when the fan commands run, so the row is
    # the first row of the pass context.
    assert seen_state_at_call[0][1] == 100


async def test_set_temperature_persists_via_restore_cache(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that setting the target temperature range is persisted for restore."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat",
            "target_temp_low": 70.0,
            "target_temp_high": 80.0,
        },
        blocking=True,
    )

    # The range lives in the restore cache (native values), not the config
    # entry.
    assert mock_config_entry.data.get("target_temp_low") is None
    assert mock_config_entry.data.get("target_temp_high") is None

    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    entity = controller.climate
    assert entity is not None
    extra_data = entity.extra_restore_state_data
    assert extra_data is not None
    stored = extra_data.as_dict()
    assert stored["native_target_temperature_low"] == 70.0
    assert stored["native_target_temperature_high"] == 80.0


async def test_set_temperature_rejects_degenerate_range(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the entity rejects a range whose low setpoint exceeds the high."""
    from homeassistant.exceptions import ServiceValidationError

    from custom_components.fan_thermostat.const import DOMAIN

    # Seed the temperature sensor so the entity is available and the state
    # attributes carry the target range.
    hass.states.async_set("sensor.bedroom_temp", "74.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    entity = controller.climate
    assert entity is not None

    # Raising the low setpoint above the existing high (78) must fail.
    with pytest.raises(ServiceValidationError):
        await entity.async_set_temperature(target_temp_low=80.0)

    # The configured range is untouched: no half-applied state.
    assert entity.native_target_temperature_low == 72.0
    assert entity.native_target_temperature_high == 78.0

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["target_temp_low"] == 72.0
    assert climate_state.attributes["target_temp_high"] == 78.0

    # The stored range is unchanged as well.
    extra_data = entity.extra_restore_state_data
    assert extra_data is not None
    stored = extra_data.as_dict()
    assert stored["native_target_temperature_low"] == 72.0
    assert stored["native_target_temperature_high"] == 78.0


async def test_restored_target_range_from_cache(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the target range is restored from the cache, not the config entry."""
    from pytest_homeassistant.common import mock_restore_cache_with_extra_data

    # The cache holds a fresher native range distinct from the config entry's
    # initial 72/78; the state attributes carry the stale values.
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "climate.bedroom_fan_thermostat",
                    "fan_only",
                    attributes={
                        "target_temp_low": 72.0,
                        "target_temp_high": 78.0,
                        "temperature_unit": "°F",
                    },
                ),
                {
                    "native_current_temperature": 74.0,
                    "native_target_temperature": None,
                    "native_target_temperature_high": 85.0,
                    "native_target_temperature_low": 71.0,
                    "native_temperature_unit": "°F",
                },
            )
        ],
    )

    hass.states.async_set("sensor.bedroom_temp", "74.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["target_temp_low"] == 71.0
    assert climate_state.attributes["target_temp_high"] == 85.0


async def test_set_temperature_survives_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the set target temperature range is kept across a reload."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: "climate.bedroom_fan_thermostat",
            "target_temp_low": 70.0,
            "target_temp_high": 80.0,
        },
        blocking=True,
    )

    # Simulate a restart: unload the entry and set it up again.
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes["target_temp_low"] == 70.0
    assert climate_state.attributes["target_temp_high"] == 80.0


async def test_startup_pass_respects_restored_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the first control pass does not command fans while a restored override is active."""
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("entity_id"), call.data.get("percentage")))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    # Override was on at shutdown (10s into a 300s override): the timer owns
    # the override and is the entity whose restore cache is read on restart.
    mock_restore_cache(
        hass,
        [
            State(
                "timer_list.bedroom_fan_thermostat_manual_override",
                "on",
                last_changed=dt_util.utcnow() - timedelta(seconds=10),
            )
        ],
    )

    # Temperature above the high setpoint: the pass would command full speed.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    assert recorded == []

    # The restored override is active, and the facade mirrors it.
    timer_state = hass.states.get("timer_list.bedroom_fan_thermostat_manual_override")
    assert timer_state is not None
    assert timer_state.state == STATE_ON
    switch_state = hass.states.get("switch.bedroom_fan_thermostat_manual_override")
    assert switch_state is not None
    assert switch_state.state == STATE_ON


async def test_startup_pass_commands_fans_when_no_override_restored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the first control pass commands fans on startup when nothing is overridden."""
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("entity_id"), call.data.get("percentage")))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    # Temperature above the high setpoint: the pass commands full speed.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    assert ("set_percentage", "fan.bedroom_fan", 100) in recorded


async def test_startup_pass_runs_when_override_timer_is_disabled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the first control pass runs even when the override timer is disabled.

    A disabled timer is never added, so async_added_to_hass never runs and
    the timer never marks the controller ready. The climate's first control
    pass must still run or the fans would never be commanded at startup.
    """
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("entity_id"), call.data.get("percentage")))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    # Disable the manual override timer through the entity registry before the
    # entry is set up, as a user would before a restart.
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "timer_list",
        DOMAIN,
        f"{mock_config_entry.unique_id}_override_timer",
        suggested_object_id="bedroom_fan_thermostat_manual_override",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    # Temperature above the high setpoint: the pass commands full speed.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    # The first control pass still ran with the disabled timer in place.
    assert ("set_percentage", "fan.bedroom_fan", 100) in recorded


async def test_motion_timeout_change_re_arms_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Changing the motion timeout re-arms the stay-on window with the new value."""
    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 300)

    # Heat above the high setpoint: the fan is on.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion stops: the 300s stay-on window starts.
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Re-configure the timeout to 600s: the armed timer is re-armed with the new value.
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 600)

    # Just past the old 300s mark the window is still pending.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=301))
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # The new 600s window elapses: the fan turns off.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=601))
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_disabled_motion_timeout_number_keeps_fan_off_after_motion_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A disabled motion timeout number is treated as 0: no stay-on window."""
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "number",
        DOMAIN,
        f"{mock_config_entry.unique_id}_motion_timeout",
        suggested_object_id="bedroom_fan_thermostat_motion_timeout",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion stops: with the timeout disabled there is no stay-on window, so
    # the fans are commanded off immediately.
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_runtime_removal_of_motion_timeout_cancels_armed_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Removing the motion timeout number at runtime cancels the armed stay-on window."""
    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 300)

    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion stops: the 300s stay-on window is armed.
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Disable the number at runtime (as the UI would): the armed window is cancelled.
    registry = er.async_get(hass)
    registry.async_update_entity(
        "number.bedroom_fan_thermostat_motion_timeout",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # The old timer must not fire afterwards either.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=301))
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_motion_timeout_rename_keeps_reacting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A registry rename of the motion timeout number does not break the stay-on window.

    The entity registry update renames the number entity in place; the
    climate must still react to its changes.
    """
    await setup_integration(hass, mock_config_entry)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 300)

    # Heat above the high setpoint: the fan is on.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Motion stops: the 300s stay-on window starts.
    hass.states.async_set("binary_sensor.bedroom_motion", "inactive", {"device_class": "motion"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Rename the entity via the entity registry (as the UI would).
    registry = er.async_get(hass)
    registry.async_update_entity(
        "number.bedroom_fan_thermostat_motion_timeout",
        new_entity_id="number.bedroom_fan_thermostat_motion_timeout_renamed",
    )
    await hass.async_block_till_done()

    # The removal and re-add events must not cancel or disturb the armed window.
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Re-configure the renamed entity: the armed timer is re-armed with the new value.
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout_renamed", 600)

    # Just past the old 300s mark the window is still pending.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=301))
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # The new 600s window elapses: the fan turns off.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=601))
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_temperature_sensor_rename_keeps_reacting_and_persists(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A registry rename of an external temperature sensor re-keys the track and persists.

    The registry update renames the external sensor in place; the climate must
    keep reacting to the renamed entity (via a track keyed on the new id) and
    persist the new entity_id to the config entry data.
    """
    # Register the external sensor in the registry (as its platform would at
    # startup), before any state is set.
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", "rest", "bedroom_temp", suggested_object_id="bedroom_temp")
    await setup_integration(hass, mock_config_entry)

    # Heat above the high setpoint: the fan is on.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Rename the entity via the entity registry (as the UI would).
    registry.async_update_entity(
        "sensor.bedroom_temp",
        new_entity_id="sensor.bedroom_temp_renamed",
    )
    await hass.async_block_till_done()

    # The rename is persisted to the config entry data.
    assert mock_config_entry.data["temperature_sensors"] == ["sensor.bedroom_temp_renamed"]

    # The renamed entity drives the climate: the re-keyed track reacts.
    hass.states.async_set("sensor.bedroom_temp_renamed", "72.0", {"device_class": "temperature"})
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # A state change on the old entity_id no longer drives the climate.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None


async def test_temperature_sensor_removal_keeps_configuration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Deleting a configured external sensor keeps the configuration.

    Registry removal is not always permanent (re-pairing a device, a crashed
    integration re-adding, an accidental delete), so the id stays in the
    in-memory lists and the config entry data, and the state track stays
    registered. The stale percentage attribute is cleared by re-writing the
    state, and the entity is picked up again if it comes back.
    """
    from custom_components.fan_thermostat.const import DOMAIN

    # Register the external sensor in the registry (as its platform would at
    # startup), before any state is set.
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", "rest", "bedroom_temp", suggested_object_id="bedroom_temp")
    await setup_integration(hass, mock_config_entry)

    # Heat above the high setpoint: the fan is on.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100

    # Remove the entity from the registry (as the platform would when the
    # sensor disappears). The owning platform removes the state too.
    registry.async_remove("sensor.bedroom_temp")
    hass.states.async_remove("sensor.bedroom_temp")
    await hass.async_block_till_done()

    # The id stays in the config entry data and the in-memory list.
    assert mock_config_entry.data["temperature_sensors"] == ["sensor.bedroom_temp"]
    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    entity = controller.climate
    assert entity is not None
    assert entity._temperature_sensor_ids == ["sensor.bedroom_temp"]

    # The stale percentage attribute is cleared by re-writing the state.
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") is None

    # If the entity returns (same id, as a re-paired device would), the
    # still-registered state track picks it up again.
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()
    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    assert climate_state.attributes.get("percentage") == 100


async def test_disabled_climate_ignores_settings_changes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A disabled climate does not act on settings changes.

    The handlers that the climate registers with the controller must be
    removed when it is removed: a settings number must not drive the removed
    entity and command fans.
    """
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("entity_id"), call.data.get("percentage")))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    await setup_integration(hass, mock_config_entry)
    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    # Disable the climate at runtime, as the UI would.
    registry = er.async_get(hass)
    registry.async_update_entity(
        "climate.bedroom_fan_thermostat",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()
    recorded.clear()

    # Changing a setting must not drive the removed climate.
    await set_number_value(hass, "number.bedroom_fan_thermostat_retrigger_time", 30)
    await set_number_value(hass, "number.bedroom_fan_thermostat_motion_timeout", 600)
    await hass.async_block_till_done()

    assert recorded == []


async def test_climate_disabled_before_setup_runs_no_startup_pass(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A climate disabled before setup never runs its startup pass or handlers."""
    recorded = []

    async def _handle_set_percentage(call: ServiceCall) -> None:
        recorded.append(("set_percentage", call.data.get("entity_id"), call.data.get("percentage")))

    hass.services.async_register("fan", "set_percentage", _handle_set_percentage)

    # Disable the climate through the entity registry before the entry is
    # set up, as a user would before a restart.
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "climate",
        DOMAIN,
        f"{mock_config_entry.unique_id}_climate",
        suggested_object_id="bedroom_fan_thermostat",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    hass.states.async_set("sensor.bedroom_temp", "85.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    # No startup control pass: the climate is never added.
    assert recorded == []

    # Changing a setting must not drive anything either.
    await set_number_value(hass, "number.bedroom_fan_thermostat_retrigger_time", 30)
    await hass.async_block_till_done()

    assert recorded == []


async def test_celsius_sensor_converted_to_native(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A sensor reporting in Celsius is converted to native Fahrenheit before use."""
    from custom_components.fan_thermostat.const import DOMAIN

    hass.states.async_set(
        "sensor.bedroom_temp",
        "23.3",
        {"device_class": "temperature", "unit_of_measurement": "°C"},
    )
    await setup_integration(hass, mock_config_entry)

    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    entity = controller.climate
    assert entity is not None
    # 23.3°C is 73.94°F: the current temperature and fan physics must both see the native value
    assert entity.native_current_temperature == pytest.approx(73.94, abs=0.1)

    climate_state = hass.states.get("climate.bedroom_fan_thermostat")
    assert climate_state is not None
    # 73.94°F sits between 72-78°F native setpoints: ~32%, not a raw-23.3 reading
    assert climate_state.attributes.get("percentage") == 32


async def test_celsius_sensor_attribute_converted_to_native(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A sensor exposing temperature via its attribute is also converted."""
    from custom_components.fan_thermostat.const import DOMAIN

    hass.states.async_set(
        "sensor.bedroom_temp",
        "24.5",
        {"device_class": "temperature", "temperature": "24.5", "unit_of_measurement": "°C"},
    )
    await setup_integration(hass, mock_config_entry)

    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    entity = controller.climate
    assert entity is not None
    # 24.5°C is 76.1°F
    assert entity.native_current_temperature == pytest.approx(76.1, abs=0.1)


async def test_unknown_sensor_unit_assumed_native(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unrecognized unit attribute logs a warning and is assumed native."""
    import logging

    from custom_components.fan_thermostat.const import DOMAIN

    with caplog.at_level(logging.WARNING, logger="custom_components.fan_thermostat.climate"):
        hass.states.async_set(
            "sensor.bedroom_temp",
            "23.3",
            {"device_class": "temperature", "unit_of_measurement": "°bogus"},
        )
        await setup_integration(hass, mock_config_entry)

    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    entity = controller.climate
    assert entity is not None
    # The value is not converted (and logs a warning) - assumed native Fahrenheit
    assert entity.native_current_temperature == pytest.approx(23.3)
    assert "Unrecognized temperature unit" in caplog.text


async def test_non_numeric_temperature_sensor_skipped(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A sensor reporting a non-numeric value is skipped with a warning."""
    import logging

    from custom_components.fan_thermostat.const import DOMAIN

    with caplog.at_level(logging.WARNING, logger="custom_components.fan_thermostat.climate"):
        hass.states.async_set("sensor.living_room_temp_1", "not-a-number", {"device_class": "temperature"})
        hass.states.async_set("sensor.living_room_temp_2", "72.0", {"device_class": "temperature"})
        await setup_integration(hass, mock_config_entry_multiple_sensors)

    controller = hass.data[DOMAIN][mock_config_entry_multiple_sensors.entry_id]
    entity = controller.climate
    assert entity is not None
    # The offending sensor is ignored; the healthy one still drives the aggregate
    assert entity.native_current_temperature == pytest.approx(72.0)
    assert "Non-numeric temperature value" in caplog.text
