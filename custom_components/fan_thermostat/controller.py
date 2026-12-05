"""Shared runtime state for a Fan Thermostat config entry."""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.timer_list import TimerListEntity
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

if TYPE_CHECKING:
    from .climate import FanThermostatClimate
    from .timer_list import FanThermostatManualOverrideTimer

_LOGGER = logging.getLogger(__name__)

# Keys of the entities that coordinate startup readiness. The manual override
# timer and the three number settings are always expected; the temperature
# operation select is only expected when multiple temperature sensors are
# configured (the select platform only creates the entity in that case).
KEY_MANUAL_OVERRIDE_TIMER = "manual_override_timer"
KEY_RETRIGGER_TIME = "retrigger_time"
KEY_MOTION_TIMEOUT = "motion_timeout"
KEY_MANUAL_OVERRIDE_TIME = "manual_override_time"
KEY_TEMPERATURE_OPERATION = "temperature_operation"

_KEY_PLATFORM = {
    KEY_MANUAL_OVERRIDE_TIMER: "timer_list",
    KEY_TEMPERATURE_OPERATION: "select",
}

# unique_id suffix per key (the timer uses the "override_timer" suffix).
_KEY_UNIQUE_SUFFIX = {
    KEY_MANUAL_OVERRIDE_TIMER: "override_timer",
}


def expected_keys(config_entry: ConfigEntry) -> list[str]:
    """Return the list of expected entity keys for this config entry."""
    keys = [KEY_MANUAL_OVERRIDE_TIMER, KEY_RETRIGGER_TIME, KEY_MOTION_TIMEOUT, KEY_MANUAL_OVERRIDE_TIME]
    temperature_sensors = config_entry.data.get("temperature_sensors", [])
    if len(temperature_sensors) >= 2:
        keys.append(KEY_TEMPERATURE_OPERATION)
    return keys


def unique_id_for(config_entry: ConfigEntry, key: str) -> str:
    """Return the entity unique_id for an expected key."""
    suffix = _KEY_UNIQUE_SUFFIX.get(key, key)
    return f"{config_entry.unique_id}_{suffix}"


def platform_for(key: str) -> str:
    """Return the entity platform for an expected key."""
    return _KEY_PLATFORM.get(key, "number")


class FanThermostatController:
    """Shared reference between an integration's entities.

    Platforms are set up concurrently (climate, number, select, switch), so
    neither entity can reliably rely on the other being registered at setup
    time. Every expected entity registers itself here as it is added; the
    first control pass is deferred until all expected entities are ready
    (a disabled entity is never added, so it is marked ready from the
    registry scan in the config entry setup instead).

    Disabled entities hold no state and are treated as feature-off/0: they
    never register, and their handles simply read back as missing.

    Startup callbacks queue on the controller and fire once every expected
    key is ready - the climate registers its first-pass callback here.

    Settings entities (numbers and the temperature operation select) push
    genuine value changes and genuine removals to the handlers registered
    via :meth:`add_setting_handler` - the climate re-arms its timers and the
    override timer re-arms its auto-clear timer from those notifications. The
    settings entities notify instead of being tracked: the entity that owns
    the value is the only one that knows when the value genuinely changed
    (a state-change track can also fire for removal and re-add events).
    """

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, expected: list[str]) -> None:
        """Initialize the controller."""
        self.hass = hass
        self.config_entry = config_entry
        self.climate: FanThermostatClimate | None = None
        self._expected = set(expected)
        self._ready: set[str] = set()
        self._entities: dict[str, NumberEntity | SelectEntity | TimerListEntity] = {}
        self._startup_callbacks: list[Callable[[], None]] = []
        self._gate_open = False
        self._setting_handlers: dict[str, list[Callable[[], None]]] = {}

    def mark_disabled_entities_ready(self, registry: er.EntityRegistry) -> None:
        """Mark disabled entities ready from the registry.

        A disabled entity is never added to hass, so async_added_to_hass
        never runs for it and the readiness gate would wait forever. A
        disabled entity holds no state, so marking it ready is correct.
        """
        for key in self._expected:
            entity_id = registry.async_get_entity_id(platform_for(key), DOMAIN, unique_id_for(self.config_entry, key))
            if entity_id is None:
                continue
            registry_entry = registry.async_get(entity_id)
            if registry_entry is not None and registry_entry.disabled:
                self.mark_ready(key)

    def register(self, key: str, entity: NumberEntity | SelectEntity | TimerListEntity) -> None:
        """Register an entity and mark its key ready."""
        self._entities[key] = entity
        self.mark_ready(key)

    def unregister(self, key: str) -> None:
        """Remove an entity from the registry (runtime disable/unload)."""
        self._entities.pop(key, None)

    def mark_ready(self, key: str) -> None:
        """Mark a key ready and fire startup callbacks when the gate opens."""
        self._ready.add(key)
        if not self._gate_open and self._ready >= self._expected:
            self._gate_open = True
            callbacks = self._startup_callbacks
            self._startup_callbacks = []
            for callback in callbacks:
                callback()

    def add_startup_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback to run once all expected entities are ready.

        If the gate is already open the callback runs immediately; otherwise
        it runs when the gate opens.
        """
        if self._gate_open:
            callback()
        else:
            self._startup_callbacks.append(callback)

    def remove_startup_callback(self, callback: Callable[[], None]) -> None:
        """Drop a pending startup callback so it never runs.

        A no-op when the callback is not pending (e.g. it already ran or the
        gate was never reached). Called when the entity that registered the
        callback is removed before the readiness gate opens.
        """
        try:
            self._startup_callbacks.remove(callback)
        except ValueError:
            pass

    def add_setting_handler(self, key: str, handler: Callable[[], None]) -> None:
        """Register a handler to run when the setting for ``key`` changes or is removed."""
        handlers = self._setting_handlers.setdefault(key, [])
        if handler not in handlers:
            handlers.append(handler)

    def remove_setting_handler(self, key: str, handler: Callable[[], None]) -> None:
        """Remove a handler previously registered for ``key``.

        A no-op when the handler is not registered (e.g. the entity was
        removed before it registered anything). Called when the entity that
        registered the handler is removed: the handler must not outlive its
        owner, or it would keep the entity alive and keep acting on its
        behalf (and drive fans the user deleted) until the config entry
        unloads.
        """
        handlers = self._setting_handlers.get(key)
        if handlers is None:
            return
        try:
            handlers.remove(handler)
        except ValueError:
            return
        if not handlers:
            del self._setting_handlers[key]

    def _running_unload_teardown(self) -> bool:
        """Return True while the config entry is being unloaded."""
        entry = self.hass.config_entries.async_get_entry(self.config_entry.entry_id)
        return entry is not None and entry.state is not ConfigEntryState.LOADED

    def _dispatch_setting_handlers(self, key: str) -> None:
        """Run the handlers registered for a key, logging failures."""
        for handler in list(self._setting_handlers.get(key, ())):
            try:
                handler()
            except Exception:  # noqa: BLE001 - log and continue
                _LOGGER.exception("Error in settings handler for %s", key)

    def notify_setting_changed(self, key: str) -> None:
        """Fire the handlers for a genuine value change of the setting."""
        self._dispatch_setting_handlers(key)

    def notify_setting_removed(self, key: str) -> None:
        """Fire the handlers for a genuine removal of the setting's entity.

        A removed entity holds no state, so the handlers must run once so the
        settings fall back to their configured defaults. During config entry
        unload this is ignored: the persisted state must survive the unload
        for the next restart.
        """
        if self._running_unload_teardown():
            return
        self._dispatch_setting_handlers(key)

    def entity_handle(self, key: str) -> NumberEntity | SelectEntity | TimerListEntity | None:
        """Return the registered entity for a key, if any."""
        return self._entities.get(key)

    def number_handle(self, key: str) -> NumberEntity | None:
        """Return the registered number entity for a key, if any."""
        entity = self._entities.get(key)
        return entity if isinstance(entity, NumberEntity) else None

    def select_handle(self) -> SelectEntity | None:
        """Return the registered temperature operation select, if any."""
        entity = self._entities.get(KEY_TEMPERATURE_OPERATION)
        return entity if isinstance(entity, SelectEntity) else None

    def timer_handle(self) -> FanThermostatManualOverrideTimer | None:
        """Return the registered manual override timer, if any."""
        # Imported lazily: importing the timer_list module here would be
        # circular (the timer platform registers with the controller).
        from .timer_list import FanThermostatManualOverrideTimer

        entity = self._entities.get(KEY_MANUAL_OVERRIDE_TIMER)
        return entity if isinstance(entity, FanThermostatManualOverrideTimer) else None


def get_controller(hass: HomeAssistant, config_entry: ConfigEntry) -> FanThermostatController | None:
    """Return the shared controller for a config entry, if registered."""
    data = hass.data.get(DOMAIN)
    if not isinstance(data, dict):
        return None
    controller = data.get(config_entry.entry_id)
    return controller if isinstance(controller, FanThermostatController) else None


def number_setting(hass: HomeAssistant, config_entry: ConfigEntry, key: str, default: int = 0) -> int:
    """Return the current integer value of a number setting, or the default.

    A disabled or not-yet-ready number entity holds no value, so the default
    is returned in that case.
    """
    controller = get_controller(hass, config_entry)
    if controller is None:
        return default
    handle = controller.number_handle(key)
    if handle is None or handle.native_value is None:
        return default
    return int(handle.native_value)


def temperature_operation(hass: HomeAssistant, config_entry: ConfigEntry, default: str = "max") -> str:
    """Return the configured temperature aggregation, or the default.

    A disabled or not-yet-ready select holds no option, so the default is
    returned in that case.
    """
    controller = get_controller(hass, config_entry)
    if controller is None:
        return default
    handle = controller.select_handle()
    if handle is None or handle.current_option is None:
        return default
    return handle.current_option


def override_active(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Return True if the manual override is currently active."""
    controller = get_controller(hass, config_entry)
    if controller is None:
        return False
    handle = controller.timer_handle()
    return handle is not None and handle.is_on
