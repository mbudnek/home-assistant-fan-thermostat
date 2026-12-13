"""The Fan Thermostat integration."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .controller import FanThermostatController, expected_keys

_LOGGER = logging.getLogger(__name__)

type FanThermostatConfigEntry = ConfigEntry[None]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = ["climate", "number", "select", "switch", "timer_list"]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Fan Thermostat component."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FanThermostatConfigEntry) -> bool:
    """Set up Fan Thermostat from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    controller = FanThermostatController(hass, entry, expected_keys(entry))
    hass.data[DOMAIN][entry.entry_id] = controller
    # A disabled entity is never added (no async_added_to_hass), so it cannot
    # gate the first control pass. Mark the disabled keys ready from the
    # registry immediately; enabled entities mark themselves ready as they
    # are added.
    controller.mark_disabled_entities_ready(er.async_get(hass))

    # Forward to the climate, number, select, switch and timer_list platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FanThermostatConfigEntry) -> bool:
    """Unload a config entry."""
    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
