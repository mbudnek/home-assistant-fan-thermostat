"""Switch platform for the Fan Thermostat manual override.

The manual override is owned by the dedicated timer list entity (see
timer_list.py): the timer is the single source of truth for the override
state - on/off, the countdown and the persisted end time. This switch is only
a facade: it keeps the override visible in the UI and forwards user actions
(turn on/off) to the timer entity.

The switch is not registered with the shared controller: only the timer
gates the first control pass. This facade mirrors the timer's state - on
startup it re-writes its state once the readiness gate opens (so the facade
reflects a restored override), and it subscribes to the timer's override-change
listeners for the rest of the session.
"""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import get_device_info
from .controller import get_controller


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fan Thermostat switch entity."""
    name: str = config_entry.data["name"]

    entity = FanThermostatManualOverride(
        config_entry=config_entry,
        name=name,
    )
    async_add_entities([entity])


class FanThermostatManualOverride(SwitchEntity):
    """A read-only mirror of the manual override carried by the timer entity.

    The visible override switch: turning it on enters manual override (the
    timer entity is driven), turning it off exits it. The switch holds no
    state of its own; it reads and writes through the timer entity.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "manual_override"
    # Fully push-driven (mirrors the timer entity); nothing to poll.
    _attr_should_poll = False

    def __init__(
        self,
        config_entry: ConfigEntry,
        name: str,
    ) -> None:
        """Initialize the manual override switch facade."""
        super().__init__()
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.unique_id}_override"
        self._attr_device_info = get_device_info(config_entry, name)

    @property
    def is_on(self) -> bool:
        """Return true if manual override is active (read through the timer)."""
        controller = get_controller(self.hass, self._config_entry)
        timer = controller.timer_handle() if controller is not None else None
        return timer.is_on if timer is not None else False

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep this switch in place when its entity_id is renamed.

        The hook is the opt-in for the in-place rename path (custom integrations
        are removed and re-added otherwise). Nothing in this entity is keyed
        on its own entity_id, so there is nothing to re-register here.
        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        controller = get_controller(self.hass, self._config_entry)
        # Subscribe and refresh the state once the readiness gate opens: the
        # timer may restore the override in the meantime, and the facade's own
        # add-time write can race that restore.
        if controller is not None:
            controller.add_startup_callback(self._register_facade)

    async def async_will_remove_from_hass(self) -> None:
        """When entity will be removed from hass."""
        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            # The pending startup callback references this entity; it must
            # not keep it alive or act on its behalf after removal. The
            # subscription, if registered, is cleaned up automatically through
            # async_on_remove.
            controller.remove_startup_callback(self._register_facade)
        await super().async_will_remove_from_hass()

    def _register_facade(self) -> None:
        """Subscribe to the timer and re-write this state (gate-open catch-up)."""
        controller = get_controller(self.hass, self._config_entry)
        if controller is None:
            return
        timer = controller.timer_handle()
        if timer is None:
            return
        self.async_on_remove(timer.add_override_listener(self._on_override_changed))
        self.async_write_ha_state()

    def _on_override_changed(self, active: bool, context: Context | None) -> None:
        """Mirror the timer's override state onto this switch."""
        del active  # the state is read through the timer at write time
        if context is not None:
            self.async_set_context(context)
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on manual override to disable automatic fan control."""
        controller = get_controller(self.hass, self._config_entry)
        timer = controller.timer_handle() if controller is not None else None
        if timer is not None:
            timer.enter(self._context)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off manual override to resume automatic fan control."""
        controller = get_controller(self.hass, self._config_entry)
        timer = controller.timer_handle() if controller is not None else None
        if timer is not None:
            timer.exit(self._context)
