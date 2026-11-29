"""Tests for the Fan Thermostat select platform."""

import pytest
from fan_thermostat.select import FanThermostatTemperatureOperation
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache

from . import setup_integration


async def test_select_rejects_unknown_option_direct_call(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """Direct entity calls reject unknown options instead of silently dropping them."""
    hass.states.async_set("sensor.living_room_temp_1", "72.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "73.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    entity = _select_entity(hass, mock_config_entry_multiple_sensors)
    assert entity is not None

    with pytest.raises(ServiceValidationError):
        await entity.async_select_option("bogus")

    # The rejected value must not be applied.
    assert entity.current_option == "max"


async def test_select_accepts_known_option_direct_call(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """Direct entity calls update the aggregation for a known option."""
    hass.states.async_set("sensor.living_room_temp_1", "72.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "73.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    entity = _select_entity(hass, mock_config_entry_multiple_sensors)
    assert entity is not None

    await entity.async_select_option("avg")

    assert entity.current_option == "avg"
    state = hass.states.get("select.living_room_fan_thermostat_temperature_operation")
    assert state is not None
    assert state.state == "avg"


async def test_select_device_info_uses_shared_model(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The temperature aggregation device reports the same model as the climate and switch."""
    hass.states.async_set("sensor.living_room_temp_1", "72.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "73.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    device = device_registry.async_get_device_by_identifier(
        ("fan_thermostat", mock_config_entry_multiple_sensors.entry_id),
        mock_config_entry_multiple_sensors.entry_id,
    )
    assert device is not None
    assert device.model == "Fan Thermostat"


async def test_select_restores_option_from_cache(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """The selected option is restored from the cache at startup."""
    mock_restore_cache(
        hass,
        [State("select.living_room_fan_thermostat_temperature_operation", "avg")],
    )
    hass.states.async_set("sensor.living_room_temp_1", "72.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "73.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    entity = _select_entity(hass, mock_config_entry_multiple_sensors)
    assert entity is not None
    assert entity.current_option == "avg"
    state = hass.states.get("select.living_room_fan_thermostat_temperature_operation")
    assert state is not None
    assert state.state == "avg"


async def test_select_ignores_invalid_restored_option(
    hass: HomeAssistant,
    mock_config_entry_multiple_sensors: MockConfigEntry,
) -> None:
    """A cached option that is not a known option falls back to the default."""
    mock_restore_cache(
        hass,
        [State("select.living_room_fan_thermostat_temperature_operation", "median")],
    )
    hass.states.async_set("sensor.living_room_temp_1", "72.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.living_room_temp_2", "73.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry_multiple_sensors)

    entity = _select_entity(hass, mock_config_entry_multiple_sensors)
    assert entity is not None
    assert entity.current_option == "max"


def _select_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> FanThermostatTemperatureOperation | None:
    """Return the registered select entity, or None if it is missing."""
    from custom_components.fan_thermostat.const import DOMAIN

    controller = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if controller is None:
        return None
    return controller.select_handle()
