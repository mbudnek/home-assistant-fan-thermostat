"""Tests for the Fan Thermostat number platform."""

import pytest
from fan_thermostat.number import FanThermostatNumberEntity
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache_with_extra_data

from . import setup_integration


async def test_number_rejects_out_of_range_direct_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Direct entity calls reject out-of-range values instead of silently dropping them."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    entity = _number_entity(hass, mock_config_entry, "retrigger_time")
    assert entity is not None

    with pytest.raises(ServiceValidationError):
        await entity.async_set_native_value(99999)

    with pytest.raises(ServiceValidationError):
        await entity.async_set_native_value(-1)

    # The out-of-range values must not be persisted or applied.
    assert entity.native_value == 0


async def test_number_accepts_in_range_direct_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Direct entity calls update the value within the range."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    entity = _number_entity(hass, mock_config_entry, "retrigger_time")
    assert entity is not None

    await entity.async_set_native_value(120)

    assert entity.native_value == 120
    state = hass.states.get("number.bedroom_fan_thermostat_retrigger_time")
    assert state is not None
    assert state.state == "120"


async def test_number_device_info_uses_shared_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The configuration number device reports the same model as the climate and switch."""
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        ("fan_thermostat", mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.model == "Fan Thermostat"


async def test_number_restores_value_from_cache(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The runtime value is restored from the cache at startup."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.bedroom_fan_thermostat_motion_timeout", "123"),
                {
                    "native_max_value": 3600,
                    "native_min_value": 0,
                    "native_step": 10,
                    "native_unit_of_measurement": "s",
                    "native_value": 123,
                },
            ),
        ],
    )
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    entity = _number_entity(hass, mock_config_entry, "motion_timeout")
    assert entity is not None
    assert entity.native_value == 123
    state = hass.states.get("number.bedroom_fan_thermostat_motion_timeout")
    assert state is not None
    assert state.state == "123"


async def test_number_clamps_restored_value_out_of_range(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A restored value beyond the range is clamped to the range."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.bedroom_fan_thermostat_motion_timeout", "99999"),
                {
                    "native_max_value": 3600,
                    "native_min_value": 0,
                    "native_step": 10,
                    "native_unit_of_measurement": "s",
                    "native_value": 99999,
                },
            ),
        ],
    )
    hass.states.async_set("sensor.bedroom_temp", "72.0", {"device_class": "temperature"})
    await setup_integration(hass, mock_config_entry)

    entity = _number_entity(hass, mock_config_entry, "motion_timeout")
    assert entity is not None
    assert entity.native_value == 3600


def _number_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    key: str,
) -> FanThermostatNumberEntity | None:
    """Return the registered number entity for a key, or None if it is missing."""
    from custom_components.fan_thermostat.const import DOMAIN

    controller = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if controller is None:
        return None
    return controller.number_handle(key)
