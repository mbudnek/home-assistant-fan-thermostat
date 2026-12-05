"""Number platform for Fan Thermostat configuration."""

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DEFAULT_MANUAL_OVERRIDE_TIME,
    DEFAULT_MOTION_TIMEOUT,
    DEFAULT_RETRIGGER_TIME,
    get_device_info,
)
from .controller import (
    KEY_MANUAL_OVERRIDE_TIME,
    KEY_MOTION_TIMEOUT,
    KEY_RETRIGGER_TIME,
    get_controller,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fan Thermostat number entities."""

    retrigger_entity = FanThermostatNumberEntity(
        config_entry=config_entry,
        key=KEY_RETRIGGER_TIME,
        default_value=DEFAULT_RETRIGGER_TIME,
        min_value=0,
        max_value=3600,
        step=10,
    )

    motion_timeout_entity = FanThermostatNumberEntity(
        config_entry=config_entry,
        key=KEY_MOTION_TIMEOUT,
        default_value=DEFAULT_MOTION_TIMEOUT,
        min_value=0,
        max_value=3600,
        step=10,
    )

    override_time_entity = FanThermostatNumberEntity(
        config_entry=config_entry,
        key=KEY_MANUAL_OVERRIDE_TIME,
        default_value=DEFAULT_MANUAL_OVERRIDE_TIME,
        min_value=0,
        max_value=86400,
        step=60,
    )

    async_add_entities([retrigger_entity, motion_timeout_entity, override_time_entity])


class FanThermostatNumberEntity(RestoreNumber):
    """Representation of a configuration number entity.

    The value lives in the entity itself (restore cache + entity state), not
    in the config entry. The entity registers with the shared controller as it
    is added so the climate entity can coordinate timers and the first control
    pass around the current configured value.

    Genuine value changes and genuine removals are pushed to the controller,
    which forwards them to the registered handlers (the climate re-arms its
    timers and re-runs a control pass; the override timer re-arms its
    auto-clear timer). Pushing from the entity is the single source of truth for "the
    value genuinely changed" - a state-change track fires for removals and
    re-adds too.
    """

    _attr_mode = NumberMode.BOX
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_icon = "mdi:timer"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    def __init__(
        self,
        config_entry: ConfigEntry,
        key: str,
        default_value: int,
        min_value: float,
        max_value: float,
        step: float,
    ) -> None:
        """Initialize the number entity."""
        self._config_entry = config_entry
        self._key = key
        self._default_value = default_value
        self._min_value = min_value
        self._max_value = max_value
        self._step = step

        self._attr_translation_key = key
        self._attr_unique_id = f"{config_entry.unique_id}_{self._key}"
        self._attr_native_value = default_value

        # Use the device name (config entry title), not the entity name
        self._attr_device_info = get_device_info(config_entry, config_entry.data.get("name", "Fan Thermostat"))

    @property
    def native_min_value(self) -> float:
        return self._min_value

    @property
    def native_max_value(self) -> float:
        return self._max_value

    @property
    def native_step(self) -> float:
        return self._step

    @property
    def native_value(self) -> float | None:
        return self._attr_native_value

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Return the state attributes."""
        return {"key": self._key}

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep this number entity in place when its entity_id is renamed.

        The hook is the opt-in for the in-place rename path (custom integrations
        are removed and re-added otherwise). Nothing in this entity is keyed on
        its own entity_id - the value lives in the entity and the controller
        holds this object - so there is nothing to re-register here.
        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        try:
            # Restore the runtime value from the restore cache, clamped to
            # the configured range. Without a usable cached value the
            # configured default stands.
            if (number_data := await self.async_get_last_number_data()) is not None:
                value = number_data.native_value
                if value is not None:
                    self._attr_native_value = int(min(max(value, self._min_value), self._max_value))
        finally:
            # Register with the shared controller. Even if the restore raised,
            # the key is marked ready so the climate's first control pass
            # never waits on a damaged entity.
            controller = get_controller(self.hass, self._config_entry)
            if controller is not None:
                controller.register(self._key, self)

    async def async_set_native_value(self, value: float) -> None:
        """Update the current value with bounds validation."""
        # Validate against min/max values. The number service validates and
        # clamps before calling this entity; this guard covers direct calls.
        if value < self._min_value or value > self._max_value:
            raise ServiceValidationError(
                f"Value {value} for {self._key} out of range [{self._min_value}, {self._max_value}]"
            )

        new_value = int(value)
        if new_value == self._attr_native_value:
            # Not a genuine change: nothing to notify.
            return

        self._attr_native_value = new_value
        self.async_write_ha_state()

        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            controller.notify_setting_changed(self._key)

    async def async_will_remove_from_hass(self) -> None:
        """When entity will be removed from hass."""
        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            controller.unregister(self._key)
            # Run the registered handlers once so the settings fall back to
            # their configured defaults (they read back as missing). Ignored
            # during config entry unload - the persisted state survives.
            controller.notify_setting_removed(self._key)
        await super().async_will_remove_from_hass()
