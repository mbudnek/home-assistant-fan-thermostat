"""Select platform for the Fan Thermostat temperature aggregation."""

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, get_device_info
from .controller import KEY_TEMPERATURE_OPERATION, FanThermostatController

TEMPERATURE_OPERATION_OPTIONS = ["min", "max", "avg"]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fan Thermostat temperature operation select."""
    temperature_sensor_ids: list[str] = config_entry.data["temperature_sensors"]
    # Only offer the aggregation option when multiple sensors are configured,
    # matching the original Hubitat app.
    if len(temperature_sensor_ids) < 2:
        return

    entity = FanThermostatTemperatureOperation(config_entry=config_entry)
    async_add_entities([entity])


class FanThermostatTemperatureOperation(SelectEntity, RestoreEntity):
    """Aggregation used to combine multiple temperature sensors.

    The selected option lives in the entity itself (restore cache + entity
    state), not in the config entry. The entity registers with the shared
    controller as it is added so the climate entity can coordinate on the
    configured operation.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "temperature_operation"
    _attr_options = TEMPERATURE_OPERATION_OPTIONS

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize the temperature operation select."""
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.unique_id}_temperature_operation"
        self._attr_device_info = get_device_info(config_entry, config_entry.data.get("name", "Fan Thermostat"))
        self._attr_current_option = "max"

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        try:
            # Restore the selected option, validated against the known
            # options. Without a usable cached option the default ("max")
            # stands.
            last_state = await self.async_get_last_state()
            if last_state is not None and last_state.state in TEMPERATURE_OPERATION_OPTIONS:
                self._attr_current_option = last_state.state
        finally:
            # Register with the shared controller. Even if the restore raised,
            # the key is marked ready so the climate's first control pass
            # never waits on a damaged entity.
            controller = self._get_controller()
            if controller is not None:
                controller.register(KEY_TEMPERATURE_OPERATION, self)

    async def async_select_option(self, option: str) -> None:
        """Update the configured aggregation."""
        # The select service validates the option before calling this entity;
        # this guard covers direct calls.
        if option not in TEMPERATURE_OPERATION_OPTIONS:
            raise ServiceValidationError(
                f"Unknown temperature operation {option!r} "
                f"(expected one of: {', '.join(TEMPERATURE_OPERATION_OPTIONS)})"
            )

        self._attr_current_option = option
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """When entity will be removed from hass."""
        controller = self._get_controller()
        if controller is not None:
            controller.unregister(KEY_TEMPERATURE_OPERATION)
        await super().async_will_remove_from_hass()

    def _get_controller(self) -> FanThermostatController | None:
        """Return the shared controller for this config entry, if available."""
        data = self.hass.data.get(DOMAIN)
        if not isinstance(data, dict):
            return None
        controller = data.get(self._config_entry.entry_id)
        if isinstance(controller, FanThermostatController):
            return controller
        return None
