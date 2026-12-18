"""Climate platform for the Fan Thermostat integration."""

import logging
import math
from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.components.climate import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
    RestoreClimate,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import PRECISION_TENTHS, STATE_OFF, STATE_ON, UnitOfTemperature
from homeassistant.core import (
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.entity_registry import EventEntityRegistryUpdatedData
from homeassistant.helpers.event import (
    async_call_later,
    async_track_entity_registry_updated_event,
    async_track_state_change_event,
)
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    DEFAULT_TARGET_TEMP_HIGH,
    DEFAULT_TARGET_TEMP_LOW,
    STARTUP_GRACE_SECONDS,
    get_device_info,
)
from .controller import (
    KEY_MANUAL_OVERRIDE_TIME,
    KEY_MOTION_TIMEOUT,
    KEY_RETRIGGER_TIME,
    KEY_TEMPERATURE_OPERATION,
    get_controller,
    number_setting,
    override_active,
    temperature_operation,
)

_LOGGER = logging.getLogger(__name__)

# State strings that count as "motion detected" for a configured motion sensor.
# Binary-sensor integrations are not uniform about what they report for a
# detecting state; this set covers the vocabulary seen in the wild (on/off is
# the canonical binary-sensor pair, plus the alternatives some integrations
# use). Any other state (off, inactive, unavailable, unknown, ...) counts as
# no motion. Documented in the README so integrations with other vocabularies
# are a known limitation rather than a surprise.
_MOTION_ON_STATES: frozenset[str] = frozenset({"on", "active", "home"})


class _ControlPassContext(Context):
    """Marker subclass of Context identifying control passes initiated by the thermostat.

    The same context object is passed to every service call the pass issues and set on
    the thermostat entity itself, so the state-change event for each fan/switch change
    carries this type (see ``homeassistant.helpers.service._with_context`` and
    ``homeassistant.core.Event``).

    The type alone does not prove causality: HA attaches the context of an
    entity's most recent service call to every state write that entity performs
    for five seconds afterwards (``homeassistant.helpers.entity``
    ``CONTEXT_RECENT_TIME_SECONDS``), so an external change (e.g. a wall
    switch flipping the fan) can carry this type too. The self-initiated check
    in ``_handle_external_change`` is therefore a conjunction: this type AND
    the reported state agreeing with the desired state
    (``_matches_desired_state``).
    """

    __slots__ = ()


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fan Thermostat climate entity."""
    name: str = config_entry.data["name"]
    temperature_sensor_ids: list[str] = config_entry.data["temperature_sensors"]
    fan_controller_ids: list[str] = config_entry.data.get("fan_controllers", [])
    motion_sensor_ids: list[str] = config_entry.data.get("motion_sensors", [])
    switch_ids: list[str] = config_entry.data.get("switches", [])

    entity = FanThermostatClimate(
        config_entry=config_entry,
        name=name,
        temperature_sensor_ids=temperature_sensor_ids,
        fan_controller_ids=fan_controller_ids,
        motion_sensor_ids=motion_sensor_ids,
        switch_ids=switch_ids,
    )
    async_add_entities([entity])


class FanThermostatClimate(RestoreClimate):
    """Representation of a Fan Thermostat climate entity.

    This entity acts as a thermostat that controls ceiling fan speed based on
    temperature readings from configured sensors. It supports:
    - Temperature-based automatic fan speed control (linear scaling)
    - Motion sensor integration (fan only runs when motion is detected)
    - Manual override to temporarily disable automatic control
    - Retrigger time to prevent rapid fan cycling

    Fan speed is controlled relative to a dual temperature range:
    - Fan turns on when current temp exceeds target_temp_low
    - Reaches 100% speed at target_temp_high
    - Speed scales linearly between the two setpoints
    """

    _attr_name = None
    _attr_has_entity_name = True
    _attr_translation_key = "fan_thermostat"
    # The climate is fully push-driven (state-change tracks, timers, service
    # calls all write state through our own callbacks); it never implements
    # async_update, so polling would only create a spurious state write every
    # 60s and a platform timer that outlives the entity.
    _attr_should_poll = False
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.FAN_ONLY]
    _attr_preset_modes = None
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_min_temp = 45
    _attr_max_temp = 95
    _attr_precision = PRECISION_TENTHS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE_RANGE | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )

    @property
    def _temperature_operation(self) -> str:
        """Return the configured temperature aggregation (min/max/avg)."""
        return temperature_operation(self.hass, self._config_entry)

    @property
    def _retrigger_time(self) -> int:
        """Return current retrigger time from the number entity."""
        return number_setting(self.hass, self._config_entry, KEY_RETRIGGER_TIME)

    @property
    def _motion_timeout(self) -> int:
        """Return current motion timeout from the number entity."""
        return number_setting(self.hass, self._config_entry, KEY_MOTION_TIMEOUT)

    @property
    def _manual_override_time(self) -> int:
        """Return current manual override time from the number entity."""
        return number_setting(self.hass, self._config_entry, KEY_MANUAL_OVERRIDE_TIME)

    def __init__(
        self,
        config_entry: ConfigEntry,
        name: str,
        temperature_sensor_ids: list[str],
        fan_controller_ids: list[str],
        motion_sensor_ids: list[str],
        switch_ids: list[str],
    ) -> None:
        """Initialize the Fan Thermostat climate entity."""
        super().__init__()
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.unique_id}_climate"
        self._attr_device_info = get_device_info(config_entry, name)

        self._temperature_sensor_ids = temperature_sensor_ids
        self._fan_controller_ids = fan_controller_ids
        self._motion_sensor_ids = motion_sensor_ids
        self._switch_ids = switch_ids

        # Internal state
        self._hvac_mode: HVACMode = HVACMode.FAN_ONLY
        # Whether the thermostat most recently commanded the fans on. This is
        # the thermostat's own command state - never the physical fan speed -
        # and is only used to arm the retrigger window on a real turn-off.
        self._fans_commanded_on: bool = False
        self._retrigger_cancel: Callable[[], None] | None = None
        self._motion_cancel: Callable[[], None] | None = None
        self._startup_ignore_timer: Callable[[], None] | None = None
        # False until the readiness gate opens and the startup callback runs.
        # Event handlers defer until then so a sensor/fan/switch event that
        # arrives before the configured settings are in place does not act on
        # stale defaults.
        self._ready: bool = False
        # Live state-change and registry-update tracks for the configured
        # external entities (temperature/fan/motion/switch), keyed by the
        # entity_id each track was established for. Re-established on a
        # registry rename (see _handle_external_entity_registry_change);
        # kept across registry removals so the entity is picked up again
        # if it returns with the same id.
        self._external_tracks: dict[str, tuple[Callable[[], None], Callable[[], None]]] = {}
        # Initial range: the defaults. The runtime range is restored from
        # the restore cache in async_added_to_hass; the defaults are only the
        # initial value used until then (and when there is nothing to restore).
        self._target_temp_low: float = DEFAULT_TARGET_TEMP_LOW
        self._target_temp_high: float = DEFAULT_TARGET_TEMP_HIGH

    @property
    def hvac_mode(self) -> HVACMode:
        return self._hvac_mode

    def _desired_percentage(self) -> int:
        """Calculate the desired fan speed from the current state.

        Pure function of the current state (HVAC mode, motion, retrigger
        window, target range) - no physical fan state is tracked. The entity
        displays this value and the control pass commands it, so the fans'
        actual speed is never read or kept.
        """
        if self._hvac_mode == HVACMode.OFF:
            return 0
        if self._retrigger_cancel is not None:
            return 0
        if self._motion_sensor_ids and not self._motion_gate_open():
            return 0
        return self._calculate_percentage()

    @property
    def hvac_action(self) -> HVACAction:
        if self._hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._desired_percentage() > 0:
            return HVACAction.FAN
        # Fan is off but mode is FAN_ONLY - within target range, so IDLE
        return HVACAction.IDLE

    def _manual_override_active(self) -> bool:
        """Return True if the manual override is active (the timer owns the state)."""
        return override_active(self.hass, self._config_entry)

    @property
    def available(self) -> bool:
        # Available when any configured input reports a usable state. An
        # input that is unknown or unavailable (or referenced but never
        # reported) is not usable, so a typo'd or dead configuration reports
        # the entity as unavailable rather than letting it look healthy.
        for entity_id in [
            *self._temperature_sensor_ids,
            *self._motion_sensor_ids,
            *self._fan_controller_ids,
            *self._switch_ids,
        ]:
            state = self.hass.states.get(entity_id)
            if state is not None and state.state not in ("unknown", "unavailable"):
                return True
        return False

    @property
    def native_current_temperature(self) -> float | None:
        return self._compute_temperature()

    @property
    def native_target_temperature_low(self) -> float | None:
        """Return the target temperature low."""
        return self._target_temp_low

    @property
    def native_target_temperature_high(self) -> float | None:
        """Return the target temperature high."""
        return self._target_temp_high

    @property
    def extra_state_attributes(self) -> dict[str, int]:
        """Return custom extra state attributes."""
        # Only include percentage when the desired speed is > 0
        desired = self._desired_percentage()
        if desired > 0:
            return {"percentage": desired}
        return {}

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep the climate in place when its entity_id is renamed.

        The hook is the opt-in for the in-place rename path (custom integrations
        are removed and re-added otherwise), so the external-entity tracks, the
        startup grace timer and the armed timers all persist across a rename;
        the restore cache is re-keyed by core. Nothing in this entity is keyed
        on its own entity_id, so there is nothing to re-register here.
        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()

        # Register with the shared controller. Platforms are set up concurrently,
        # so the override timer may be added before (or after) this entity. The
        # timer owns the manual override state, so the climate only queries it;
        # on startup the gate is evaluated fresh for every control pass.
        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            controller.climate = self

        # Restore the HVAC mode
        last_state = await self.async_get_last_state()
        if last_state is not None:
            try:
                self._hvac_mode = HVACMode(last_state.state) if last_state.state else HVACMode.FAN_ONLY
            except ValueError:
                # Unavailable/unknown/invalid state at shutdown - fall back to FAN_ONLY
                self._hvac_mode = HVACMode.FAN_ONLY

        # Restore the target temperature range from the restore cache. The
        # cache holds the runtime-updated values in native units (never the
        # display-rounded state attributes), so the setpoints survive
        # restarts losslessly. The constructor's const defaults are only the
        # initial range used when there is nothing usable to restore.
        if (climate_data := await self.async_get_last_climate_data(validate_range=True)) is not None:
            restored_low = climate_data.native_target_temperature_low
            restored_high = climate_data.native_target_temperature_high
            # Only adopt the cached pair when it forms a usable range: both
            # values present and ordered. A partial or inconsistent pair
            # (e.g. a hand-edited cache) leaves the constructor defaults in
            # place rather than a broken or ambiguous range.
            if restored_low is not None and restored_high is not None and restored_low <= restored_high:
                self._target_temp_low = restored_low
                self._target_temp_high = restored_high

        # Subscribe to the configured external entities (temperature sensors,
        # fan controllers, motion sensors and switches). Each track is kept in
        # a dict so a registry rename can re-establish it under the new id
        # (see _handle_external_entity_registry_change). The tracks are torn
        # down on removal via the registered on_remove callback.
        self.async_on_remove(self._cancel_external_tracks)
        for entity_id in [
            *self._temperature_sensor_ids,
            *self._fan_controller_ids,
            *self._motion_sensor_ids,
            *self._switch_ids,
        ]:
            self._track_external_entity(entity_id)

        # Arm the startup grace window: fan/switch integrations report their own
        # state when they boot, and that boot report was not requested by the
        # thermostat. While the window is pending, external-change events are
        # ignored so a boot report cannot flip the manual override on.
        self._startup_ignore_timer = async_call_later(
            self.hass, STARTUP_GRACE_SECONDS, self._clear_startup_ignore_timer
        )

        # Control fans on startup. The desired speed is recalculated from the
        # current state of the sensors - the fan's speed is never recovered
        # from the previous session (fans may cycle off/on on reboot).
        #
        # The startup callback fires once every expected entity (the override
        # timer, the numbers, and the temperature operation select when
        # configured) is ready - or has been marked ready as disabled. The
        # first pass must run with the restored override in place (otherwise
        # the fans can be commanded on while the override is active).
        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            controller.add_startup_callback(self._startup_setup)
        else:
            self._startup_setup()

    def _startup_setup(self) -> None:
        """Run once the readiness gate is open: register settings handlers and do the first pass."""
        _LOGGER.debug("startup_gate_open: registering settings handlers, running first control pass")
        self._ready = True
        self._register_settings_handlers()
        self._startup_control_pass()

    def _register_settings_handlers(self) -> None:
        """Register handlers to react to genuine changes/removals of the configured settings.

        The climate reacts to changes of the configured values by re-arming
        timers and re-running a control pass. The manual override time is
        excluded: the override timer owns the auto-clear timer and reacts to
        its change itself. The handlers are registered with the shared controller:
        the settings entities push genuine changes (and genuine removals) to
        them, so the climate does not need to track the entities themselves
        - and a registry rename of a settings entity cannot leave a stale
        track behind.
        """
        controller = get_controller(self.hass, self._config_entry)
        if controller is None:
            return
        controller.add_setting_handler(KEY_RETRIGGER_TIME, self._handle_retrigger_time_changed)
        controller.add_setting_handler(KEY_MOTION_TIMEOUT, self._handle_motion_timeout_changed)
        controller.add_setting_handler(KEY_TEMPERATURE_OPERATION, self._handle_temperature_operation_changed)

    def _external_entity_lists(self) -> list[tuple[str, str]]:
        """Return the (attribute, config-entry-data key) pairs of external-entity lists."""
        return [
            ("_temperature_sensor_ids", "temperature_sensors"),
            ("_fan_controller_ids", "fan_controllers"),
            ("_motion_sensor_ids", "motion_sensors"),
            ("_switch_ids", "switches"),
        ]

    def _track_external_entity(self, entity_id: str) -> None:
        """Track an external entity's state changes and its registry update/removal."""
        if entity_id in self._external_tracks:
            return
        state_cancel = async_track_state_change_event(self.hass, {entity_id}, self._on_state_changed)
        registry_cancel = async_track_entity_registry_updated_event(
            self.hass, {entity_id}, self._handle_external_entity_registry_change
        )
        self._external_tracks[entity_id] = (state_cancel, registry_cancel)
        _LOGGER.debug("external_track_established entity=%s", entity_id)

    def _untrack_external_entity(self, entity_id: str) -> None:
        """Tear the state-change and registry-update tracks for an external entity down."""
        tracks = self._external_tracks.pop(entity_id, None)
        if tracks is None:
            return
        for cancel in tracks:
            cancel()

    def _cancel_external_tracks(self) -> None:
        """Tear down every external-entity track. Called when the climate is removed."""
        for entity_id in list(self._external_tracks):
            self._untrack_external_entity(entity_id)

    @callback
    def _handle_external_entity_registry_change(self, event: Event[EventEntityRegistryUpdatedData]) -> None:
        """React to a configured external entity being renamed or removed.

        On a rename the state-change track established against the old
        entity_id is cancelled and re-established under the new id; the
        in-memory id lists and the config entry data (which stores entity_ids)
        are kept in sync; neither the running timers nor the state are
        disturbed.

        On a removal the configuration is left alone: registry removal is
        not always permanent (re-pairing a device, a crashed integration
        re-adding, an accidental delete), so the id stays in the in-memory
        lists and the config entry data, and the tracks stay registered. If
        the entity returns with the same id, the still-registered state track
        picks it up again. The state track below sees the state disappear and
        re-writes the climate so any attribute derived from the reduced
        inputs (e.g. the percentage) drops off. Running timers and fans are
        not disturbed: with the last temperature sensor gone the temperature
        is unknown and the temperature check leaves the fans as they were.
        """
        data = event.data
        action = data.get("action")
        if action not in ("update", "remove"):
            # "create" and unknown actions carry nothing to react to.
            return

        # Ignored while the config entry is being unloaded: the climate is
        # being torn down and re-tracking/persisting would be pointless.
        entry = self.hass.config_entries.async_get_entry(self._config_entry.entry_id)
        if entry is not None and entry.state is not ConfigEntryState.LOADED:
            return

        if action == "update":
            old_id = data.get("old_entity_id")
            new_id = data.get("entity_id")
            if not old_id or not new_id or old_id == new_id:
                return

            self._untrack_external_entity(old_id)
            self._track_external_entity(new_id)

            new_data = dict(self._config_entry.data)
            changed = False
            for attr, key in self._external_entity_lists():
                current = getattr(self, attr)
                if old_id in current:
                    renamed = [new_id if entity_id == old_id else entity_id for entity_id in current]
                    setattr(self, attr, renamed)
                    new_data[key] = renamed
                    changed = True
            if changed:
                _LOGGER.debug("External entity %s renamed to %s", old_id, new_id)
                self.hass.config_entries.async_update_entry(self._config_entry, data=new_data)
        else:
            removed_id = data.get("entity_id")
            if not removed_id:
                return
            _LOGGER.debug("External entity %s removed", removed_id)
            # Nothing to rewrite here: the id stays in the configuration and
            # the tracks stay registered, so if the entity returns with the
            # same id the climate picks it up again. The state track below
            # sees the state disappear and re-writes the climate so any
            # attribute derived from the reduced inputs (e.g. the percentage)
            # drops off. Removing the entity never commands fans off: the
            # reduced configuration is treated as "unknown", not as "off".

    def _startup_control_pass(self) -> None:
        """Run the first control pass; the pass writes the thermostat state."""
        self._control_fans(self._new_trigger_context())

    def _handle_retrigger_time_changed(self) -> None:
        """Re-arm the retrigger window after the retrigger time changed."""
        _LOGGER.debug("setting_changed retrigger_time=%s", self._retrigger_time)
        context = self._new_trigger_context()
        if self._retrigger_cancel is not None:
            self._cancel_retrigger_timer()
            if self._retrigger_time > 0:
                self._retrigger_cancel = async_call_later(
                    self.hass, self._retrigger_time, self._handle_retrigger_elapsed
                )
        self._control_fans(context)

    def _handle_motion_timeout_changed(self) -> None:
        """Re-arm the motion stay-on window after the motion timeout changed."""
        _LOGGER.debug("setting_changed motion_timeout=%s", self._motion_timeout)
        context = self._new_trigger_context()
        window_active = self._motion_cancel is not None
        self._cancel_motion_timer()
        if window_active and not self._motion_present_now() and self._motion_timeout > 0:
            # Motion just stopped: keep the fans on for the new timeout.
            self._motion_cancel = async_call_later(
                self.hass,
                self._motion_timeout,
                self._handle_motion_timeout_elapsed,
            )
        self._control_fans(context)

    def _handle_temperature_operation_changed(self) -> None:
        """Re-run a control pass after the temperature operation changed."""
        _LOGGER.debug("setting_changed temperature_operation=%s", self._temperature_operation)
        context = self._new_trigger_context()
        self._control_fans(context)

    @callback
    def _on_state_changed(self, event: Event[EventStateChangedData]) -> None:
        """Handle state change events from sensors."""
        entity_id = event.data.get("entity_id")
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        _LOGGER.debug(
            "state_event entity=%s old=%s new=%s ctx=%s user=%s parent=%s",
            entity_id,
            old_state.state if old_state is not None else None,
            new_state.state if new_state is not None else None,
            event.context.id,
            event.context.user_id,
            event.context.parent_id,
        )
        if not self._ready:
            # Defer every sensor/fan/switch event until the readiness gate is
            # open: the first pass runs with the restored settings in place.
            return
        # A removal event (state gone) is handled below like any other
        # state change - with the input gone, the reduced configuration is
        # treated as "unknown": the state is re-written (attributes derived
        # from it drop off) and no fan commands are issued for temperature
        # and unknown inputs. The motion stay-on window keeps the fans on
        # for its configured timeout, as for an unavailable motion sensor.

        if entity_id in self._temperature_sensor_ids:
            _LOGGER.debug("state_event_branch entity=%s kind=temperature", entity_id)
            context = self._new_trigger_context(parent_id=event.context.id)
            self._control_fans(context)
            return

        if entity_id in self._motion_sensor_ids:
            # The active->inactive transition arms the stay-on window, and the
            # inactive->active transition cancels it. The gate itself is
            # computed fresh for every control pass.
            was_active = self._motion_present_before_event(entity_id, event.data.get("old_state"))
            is_active = self._motion_present_now()
            _LOGGER.debug("motion_event entity=%s was_active=%s is_active=%s", entity_id, was_active, is_active)
            if was_active and not is_active and self._motion_timeout > 0 and self._motion_cancel is None:
                # Motion just stopped: keep the fans on for the timeout.
                self._motion_cancel = async_call_later(
                    self.hass,
                    self._motion_timeout,
                    self._handle_motion_timeout_elapsed,
                )
            elif not was_active and is_active:
                # Motion resumed after a stop: cancel the keep-on window.
                self._cancel_motion_timer()
            context = self._new_trigger_context(parent_id=event.context.id)
            self._control_fans(context)
            return

        if entity_id in self._fan_controller_ids or entity_id in self._switch_ids:
            _LOGGER.debug("state_event_branch entity=%s kind=fan_or_switch", entity_id)
            self._handle_external_change(entity_id, event)
            self.async_write_ha_state()
        else:
            _LOGGER.debug("state_event_branch entity=%s kind=untracked (not configured)", entity_id)

    def _compute_temperature(self) -> float | None:
        """Compute the aggregated temperature from the current sensor states.

        Sensor states report their own unit, so each value is converted to the
        native unit (°F) before aggregation and comparison against the
        configured setpoints. A sensor without a unit attribute is assumed to
        report in the native unit.
        """
        temperatures = []
        for sensor_id in self._temperature_sensor_ids:
            state = self.hass.states.get(sensor_id)
            if state is not None and state.state not in ("unknown", "unavailable"):
                # Try attributes["temperature"] first (standard sensor attribute),
                # then fall back to state.value itself for sensors that use raw values
                temp = state.attributes.get("temperature")
                if temp is None:
                    temp = state.state
                try:
                    temp = float(temp)
                except ValueError, TypeError:
                    _LOGGER.warning(
                        "Non-numeric temperature value %r from %s; ignoring sensor",
                        temp,
                        sensor_id,
                    )
                    continue
                sensor_unit = state.attributes.get("unit_of_measurement")
                if sensor_unit is not None and sensor_unit != self._attr_native_temperature_unit:
                    try:
                        temp = TemperatureConverter.convert(temp, sensor_unit, self._attr_native_temperature_unit)
                    except HomeAssistantError:
                        _LOGGER.warning(
                            "Unrecognized temperature unit %s from %s; assuming %s",
                            sensor_unit,
                            sensor_id,
                            self._attr_native_temperature_unit,
                        )
                temperatures.append(temp)

        if not temperatures:
            return None

        operation = self._temperature_operation
        if operation == "min":
            return min(temperatures)
        if operation == "avg":
            return sum(temperatures) / len(temperatures)
        return max(temperatures)

    def _motion_present_now(self) -> bool:
        """Return True if any configured motion sensor currently reports motion."""
        for sensor_id in self._motion_sensor_ids:
            state = self.hass.states.get(sensor_id)
            if state is not None and state.state in _MOTION_ON_STATES:
                return True
        return False

    def _motion_present_before_event(self, entity_id: str, old_state: State | None) -> bool:
        """Return True if any configured motion sensor reported motion before this event."""
        for sensor_id in self._motion_sensor_ids:
            if sensor_id == entity_id:
                old_str = old_state.state if old_state is not None else None
            else:
                state = self.hass.states.get(sensor_id)
                old_str = state.state if state is not None else None
            if old_str in _MOTION_ON_STATES:
                return True
        return False

    def _motion_gate_open(self) -> bool:
        """Return True if the motion gate should allow the fans.

        The gate is open when any configured motion sensor reports motion, or
        when the stay-on window (armed by the latest active->inactive
        transition) is still pending. No motion sensors configured means no
        gate at all.
        """
        if not self._motion_sensor_ids:
            return True
        return self._motion_present_now() or self._motion_cancel is not None

    @callback
    def _handle_motion_timeout_elapsed(self, _time: datetime) -> None:
        """Motion has been inactive for the configured timeout."""
        _LOGGER.debug("motion_timeout_elapsed: stay-on window expired")
        self._motion_cancel = None
        self._control_fans(self._new_trigger_context())

    @callback
    def _handle_retrigger_elapsed(self, _time: datetime) -> None:
        """Retrigger window elapsed: fans may turn back on if motion and temperature warrant."""
        _LOGGER.debug("retrigger_window_elapsed")
        self._retrigger_cancel = None
        self._control_fans(self._new_trigger_context())

    def _control_fans(self, context: Context) -> None:
        """Control the fans based on temperature, motion, and settings.

        ``context`` is the trigger context for this control pass: it is
        passed to every service call the pass issues and set on this
        entity, so the Activity details trace can link the originating
        sensor (or the caller) to the fan/switch changes.

        The thermostat's state is written at the TOP of the pass, before
        any guard or command: the write is a pure function of current state
        (the desired percentage is not derived from the fan commands issued
        by the pass), and it makes the thermostat the first row of the
        pass's context, so the fan/switch rows augment with the thermostat
        as the state origin instead of with the first call_service row.

        Fan speed is controlled relative to a dual temperature range (target_temp_low to target_temp_high):
        1. If HVAC mode is OFF, do nothing (the thermostat is off, not the fans)
        2. If manual override is active, do nothing (manual control)
        3. If inside the retrigger window, fans remain off
        4. If motion sensors are configured and no motion is detected, turn fans off
        5. If current temp <= target_temp_low, fan is off (0%)
        6. If current temp >= target_temp_high, fan is at full speed (100%)
        7. Between these points, scale fan speed linearly based on position in the range

        Turning the fans off (from any of these paths other than HVAC mode OFF)
        starts the retrigger window, so the fans do not restart immediately.

        The desired speed is recalculated from the current sensor state on
        every pass - the physical state of the fans is never read or remembered.
        """
        # Write the thermostat state first (see the docstring): the state
        # row becomes the first row of this context, so the fan/switch rows
        # in the Activity details trace carry it as the state origin.
        self.async_write_ha_state()

        _LOGGER.debug(
            "control_pass enter ctx=%s hvac=%s override=%s retrigger_pending=%s motion_gate=%s temp=%s",
            context.id,
            self._hvac_mode,
            self._manual_override_active(),
            self._retrigger_cancel is not None,
            self._motion_gate_open(),
            self._compute_temperature(),
        )

        # 1. HVAC mode off - the thermostat is off, not the fans. Do nothing:
        # the physical fans stay exactly as the user left them.
        if self._hvac_mode == HVACMode.OFF:
            _LOGGER.debug("control_pass exit ctx=%s reason=hvac_off", context.id)
            return

        # 2. Manual override active
        if self._manual_override_active():
            _LOGGER.debug("control_pass exit ctx=%s reason=override_active", context.id)
            return

        # 3. Retrigger window: fans must remain off even if motion is
        # re-detected or temperature warrants it. The window was started when
        # the fans went off, so it must not be restarted here.
        if self._retrigger_cancel is not None:
            _LOGGER.debug("control_pass exit ctx=%s reason=retrigger_window_pending", context.id)
            self._set_all_fans_off(context)
            return

        # 4. Motion check (only relevant when motion sensors are configured)
        if self._motion_sensor_ids and not self._motion_gate_open():
            _LOGGER.debug("control_pass exit ctx=%s reason=motion_gate_closed", context.id)
            self._set_all_fans_off(context)
            if self._fans_commanded_on:
                self._arm_retrigger_timer()
            self._fans_commanded_on = False
            return

        # 5. Temperature check - only when current temp is known
        if self._compute_temperature() is None:
            _LOGGER.debug("control_pass exit ctx=%s reason=temperature_unknown", context.id)
            return

        # Calculate fan percentage based on target temperature range
        percentage = self._calculate_percentage()
        _LOGGER.debug("control_pass command ctx=%s percentage=%s", context.id, percentage)

        if percentage > 0:
            self._set_all_fans_on(percentage, context)
            self._fans_commanded_on = True
        else:
            self._set_all_fans_off(context)
            if self._fans_commanded_on:
                self._arm_retrigger_timer()
            self._fans_commanded_on = False

    def _calculate_percentage(self) -> int:
        """Calculate fan speed percentage based on current temperature relative to target range.

        Uses the thermostat's target temperature range as the reference point:
        - At or below target_temp_low: 0% (fan off)
        - At or above target_temp_high: 100% (full speed)
        - Between: linear interpolation based on position in the range
        """
        current = self._compute_temperature()
        _LOGGER.debug(
            "pct_calc current=%s low=%s high=%s",
            current,
            self._target_temp_low,
            self._target_temp_high,
        )

        # If we don't have a temperature reading yet, return 0
        if current is None:
            return 0

        # Below or at target_temp_low, fan is off
        if current <= self._target_temp_low:
            return 0

        # At or above target_temp_high, fan is at full speed
        if current >= self._target_temp_high:
            return 100

        # Linear interpolation between low and high
        range_size = self._target_temp_high - self._target_temp_low
        if range_size == 0:
            return 0
        deviation = current - self._target_temp_low
        percentage = (deviation / range_size) * 100
        return round(max(0, min(100, percentage)))

    def _new_trigger_context(self, parent_id: str | None = None) -> Context:
        """Create and register the trigger context for one control pass.

        Mirrors the automation/script convention: a fresh Context per pass
        whose parent_id is the id of the context that triggered the pass
        (the sensor event's context, or the call context from the UI/service).
        The same context is passed to every service call the pass issues
        and set on this entity, so the Activity details trace can link the
        originator to the fan/switch changes (and the thermostat itself).
        The thermostat writes its state at the top of the pass (see
        ``_control_fans``), so the thermostat row is the first row of this
        context and the fan/switch rows augment with it as state origin.

        The marker subclass doubles as the self-initiation check in
        ``_handle_external_change``: the state-change events for the calls in
        this pass carry this same context, so ``isinstance`` on the event's
        context proves the change came from us (see ``_ControlPassContext``).
        """
        context = _ControlPassContext(parent_id=parent_id)
        self.async_set_context(context)
        return context

    def _call_service(self, domain: str, service: str, data: dict[str, str | int], context: Context) -> None:
        """Fire-and-forget a service call under a control-pass trigger context.

        The state-change event fired by the called entity carries the same
        context (the same provenance the Activity details trace is built
        from), so the event can be matched to this pass by context id instead
        of by comparing reported state.

        Failures are logged, never silently swallowed, and never propagated
        into the caller (fan control must not take down the thermostat).
        """

        _LOGGER.debug(
            "service_call domain=%s service=%s entity=%s data=%s ctx=%s",
            domain,
            service,
            data.get("entity_id"),
            data,
            context.id,
        )

        async def _call() -> None:
            try:
                await self.hass.services.async_call(domain, service, data, context=context)
            except Exception as err:  # noqa: BLE001 - log and continue
                _LOGGER.warning(
                    "Failed to call %s.%s for %s: %s",
                    domain,
                    service,
                    data.get("entity_id"),
                    err,
                )

        self._config_entry.async_create_task(
            self.hass, _call(), name=f"fan_thermostat.{service}.{data.get('entity_id')}"
        )

    def _set_all_fans_on(self, percentage: int, context: Context) -> None:
        """Set all fan controllers to the given percentage and turn on all switches."""
        for fan_id in self._fan_controller_ids:
            self._call_service(
                "fan",
                "set_percentage",
                {"entity_id": fan_id, "percentage": percentage},
                context,
            )
        for sw_id in self._switch_ids:
            self._call_service("switch", "turn_on", {"entity_id": sw_id}, context)

    def _set_all_fans_off(self, context: Context) -> None:
        """Turn off all fan controllers and switches."""
        for fan_id in self._fan_controller_ids:
            self._call_service("fan", "turn_off", {"entity_id": fan_id}, context)
        for sw_id in self._switch_ids:
            self._call_service("switch", "turn_off", {"entity_id": sw_id}, context)

    def _handle_external_change(self, entity_id: str, event: Event[EventStateChangedData]) -> None:
        """Handle changes to fan controllers or switches from external sources.

        When an external source (wall switch, automation, etc.) toggles a fan/switch,
        this triggers manual override mode to prevent the thermostat from fighting
        with the user's intent. A notification is logged for visibility.
        Changes initiated by the thermostat itself are ignored: the state-change
        event for those calls carries the same control-pass context object we
        issued, so the event is matched by context type.

        Two further kinds of events are never manual override either:
        - boot reports: fan/switch integrations report their own state when they
          start, which is not a user intent. The startup grace window (armed in
          async_added_to_hass) ignores any such event for a short time after
          setup.
        - consistent reports: a reported state that matches what the thermostat
          would have commanded is not a divergence from the user's intent -
          the thermostat would have set it to the same value anyway.
        """
        if entity_id not in self._fan_controller_ids and entity_id not in self._switch_ids:
            _LOGGER.debug("override_gate_drop entity=%s reason=not_configured_fan_or_switch", entity_id)
            return

        if event.data.get("new_state") is None:
            _LOGGER.debug("override_gate_drop entity=%s reason=new_state_none (removal)", entity_id)
            return

        context = event.context
        if isinstance(context, _ControlPassContext) and self._matches_desired_state(entity_id, event):
            # The change went through one of our service calls AND the reported
            # state agrees with what we would have commanded: our own echo,
            # never a manual override. The marker type alone is not proof of
            # causality - HA attaches our context to every state write the fan
            # makes for five seconds after our service call, so an external
            # change (e.g. a wall switch flip) riding that context also
            # carries this type; only the state-consistency check tells the
            # two apart.
            _LOGGER.debug("override_gate_drop entity=%s reason=self_initiated_context ctx=%s", entity_id, context.id)
            return

        if self._startup_ignore_timer is not None:
            # Boot report from the fan/switch integration's own startup: it
            # was not requested by the thermostat, so it cannot be a user's
            # intent. Ignore it rather than entering manual override.
            _LOGGER.debug("override_gate_drop entity=%s reason=startup_grace_window", entity_id)
            return

        if self._matches_desired_state(entity_id, event):
            # The reported state is consistent with what the thermostat would
            # have commanded: not an external change, just a report of the
            # state the user (or the thermostat) already asked for.
            _LOGGER.debug("override_gate_drop entity=%s reason=matches_desired_state", entity_id)
            return

        if self._manual_override_time <= 0:
            # Automatic manual override is disabled (0s time): the change is
            # left to the user's control instead of stopping the thermostat.
            _LOGGER.debug("override_gate_drop entity=%s reason=manual_override_time_zero", entity_id)
            return
        _LOGGER.info("External change detected on %s (ctx=%s) - entering manual override mode", entity_id, context.id)
        # Link the override's state write (the visible override transition) to
        # the external event, the same convention automations use for their
        # own state row. The context is the event's own context and carries
        # the user attribution of the originating change. Note it can still be
        # a marker context: HA attaches the context of the thermostat's last
        # service call to every state write of the fan for five seconds, so a
        # wall-switch flip can ride it. That does not affect attribution -
        # the marker's parent_id still links back to the originating event.
        controller = get_controller(self.hass, self._config_entry)
        timer_handle = controller.timer_handle() if controller is not None else None
        if timer_handle is not None:
            timer_handle.enter(context)

    def _reported_fan_percentage(self, new_state: State | None) -> int | None:
        """Return the reported fan percentage from a state, or None if indeterminate.

        An off fan reports 0%; anything else is only comparable when the
        reported state carries a numeric percentage.
        """
        if new_state is None:
            return None
        if new_state.state == STATE_OFF:
            return 0
        percentage = new_state.attributes.get("percentage")
        if percentage is None:
            return None
        try:
            return int(percentage)
        except TypeError, ValueError:
            return None

    def _fan_percentage_step(self, new_state: State | None) -> float | None:
        """Return the fan's percentage_step from its state attributes, or None.

        None means the fan does not quantize speed (no SET_SPEED support), so
        percentages are compared exactly. A non-positive or non-numeric value
        is treated as absent rather than trusted.
        """
        if new_state is None:
            return None
        step = new_state.attributes.get("percentage_step")
        if step is None:
            return None
        try:
            step_f = float(step)
        except TypeError, ValueError:
            return None
        return step_f if step_f > 0 else None

    def _snap_to_step(self, value: int, step: float) -> float:
        """Snap a percentage onto the fan's percentage_step grid.

        A stepped fan maps any requested percentage in ((k-1)*step, k*step] to
        the grid point k*step (a 3-speed fan with step 33.33... maps 1-33 to
        33, 34-66 to 66, 67-100 to 100). Ceil-quantization reproduces that
        band mapping; it is applied symmetrically to both the reported and the
        desired value, so grid-consistent values compare equal whether the fan
        reports the exact grid point (33.33...) or an integer approximation of
        it (33).
        """
        if value <= 0:
            return 0.0
        return min(100.0, math.ceil(value / step) * step)

    def _matches_desired_state(self, entity_id: str, event: Event[EventStateChangedData]) -> bool:
        """Return True if the reported state is consistent with the desired state.

        Fans are compared by percentage band: a stepped fan quantizes speed to
        its percentage_step grid (a 3-speed fan reports 0/33/66/100 for a step
        of 33.33...), so the raw desired percentage never equals the reported
        value. Both sides are snapped onto the fan's grid before comparison.
        Fans without a percentage_step attribute fall back to exact comparison.
        Switches carry no speed, so a consistent report is simply one that
        agrees with the desired on/off.
        """
        new_state = event.data.get("new_state")
        if entity_id in self._fan_controller_ids:
            reported = self._reported_fan_percentage(new_state)
            desired = self._desired_percentage()
            if reported is None:
                _LOGGER.debug("matches_desired entity=%s reported=None desired=%s -> False", entity_id, desired)
                return False
            step = self._fan_percentage_step(new_state)
            if step is not None:
                reported_band = self._snap_to_step(reported, step)
                desired_band = self._snap_to_step(desired, step)
                _LOGGER.debug(
                    "matches_desired entity=%s reported=%s desired=%s step=%s reported_band=%s desired_band=%s",
                    entity_id,
                    reported,
                    desired,
                    step,
                    reported_band,
                    desired_band,
                )
                return reported_band == desired_band
            _LOGGER.debug("matches_desired entity=%s reported=%s desired=%s", entity_id, reported, desired)
            return reported == desired
        if entity_id in self._switch_ids:
            desired_on = self._desired_percentage() > 0
            if new_state is None:
                _LOGGER.debug("matches_desired entity=%s new_state=None desired_on=%s -> False", entity_id, desired_on)
                return False
            reported_on = new_state.state == STATE_ON
            _LOGGER.debug("matches_desired entity=%s reported_on=%s desired_on=%s", entity_id, reported_on, desired_on)
            return reported_on == desired_on
        _LOGGER.debug("matches_desired entity=%s not_a_fan_or_switch -> False", entity_id)
        return False

    @callback
    def _clear_startup_ignore_timer(self, _time: datetime) -> None:
        """Startup grace window elapsed: manual override detection is back on."""
        _LOGGER.debug("startup_grace_window_elapsed: override detection active")
        self._startup_ignore_timer = None

    def _cancel_startup_ignore_timer(self) -> None:
        """Cancel the startup grace window timer."""
        if self._startup_ignore_timer is not None:
            self._startup_ignore_timer()
            self._startup_ignore_timer = None

    @callback
    def _on_override_changed(self, active: bool, context: Context | None = None) -> None:
        """React to the manual override state change.

        The timer owns the override state; the climate only reacts to it.
        On enter the gate is evaluated fresh for every control pass, so there
        is nothing to record. On exit, automatic control resumes.

        ``context`` is the context of the event that cleared the override
        (the timer's own context at the time it wrote its state, or None
        when that has been dropped - e.g. the auto-clear timer). The exit
        pass parents its fresh trigger context to it, so the Activity
        details trace links the fan changes to that event - the user's
        action, or nothing at all when the timer fired.
        """
        _LOGGER.debug("override_changed active=%s ctx=%s", active, context.id if context is not None else None)
        if not self._ready:
            return
        if not active:
            parent_id = context.id if context is not None else None
            self._control_fans(self._new_trigger_context(parent_id=parent_id))
        else:
            # On enter no control pass runs: the thermostat does not react,
            # but the state still needs writing so the override transition
            # is visible.
            self.async_write_ha_state()

    def _cancel_motion_timer(self) -> None:
        """Cancel the motion inactive timer."""
        if self._motion_cancel is not None:
            self._motion_cancel()
            self._motion_cancel = None

    def _cancel_retrigger_timer(self) -> None:
        """Cancel the retrigger timer."""
        if self._retrigger_cancel is not None:
            self._retrigger_cancel()
            self._retrigger_cancel = None

    def _arm_retrigger_timer(self) -> None:
        """Start the retrigger window so fans cannot restart immediately.

        A pending window is left running: it is anchored to the time the fans
        last went off and must not be extended by repeated turn-off commands.
        """
        if self._retrigger_time <= 0:
            _LOGGER.debug("retrigger_not_armed reason=time_zero")
            return
        if self._retrigger_cancel is not None:
            _LOGGER.debug("retrigger_not_armed reason=window_already_pending")
            return
        _LOGGER.debug("retrigger_armed time=%s", self._retrigger_time)
        self._retrigger_cancel = async_call_later(self.hass, self._retrigger_time, self._handle_retrigger_elapsed)

    async def async_will_remove_from_hass(self) -> None:
        """When entity will be removed from hass, cancel all timers."""
        self._cancel_motion_timer()
        self._cancel_retrigger_timer()
        self._cancel_startup_ignore_timer()
        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            # Handlers and the pending startup callback reference this entity;
            # they must not keep it alive or act on its behalf after removal.
            controller.remove_setting_handler(KEY_RETRIGGER_TIME, self._handle_retrigger_time_changed)
            controller.remove_setting_handler(KEY_MOTION_TIMEOUT, self._handle_motion_timeout_changed)
            controller.remove_setting_handler(KEY_TEMPERATURE_OPERATION, self._handle_temperature_operation_changed)
            controller.remove_startup_callback(self._startup_setup)
            if controller.climate is self:
                controller.climate = None
        await super().async_will_remove_from_hass()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        self._hvac_mode = hvac_mode
        # HVAC mode OFF means the thermostat is off, not the fans: no fan
        # commands are issued, the physical fans stay exactly as the user
        # left them. Reset the thermostat's own command state so no
        # retrigger window is armed by a turn-off the thermostat never issued.
        if hvac_mode == HVACMode.OFF:
            self._fans_commanded_on = False
            self.async_write_ha_state()
            return
        # Service calls set the entity's context to the caller's context;
        # use it as the parent so the trace links the caller to the fans.
        parent_id = self._context.id if self._context is not None else None
        context = self._new_trigger_context(parent_id=parent_id)
        self._control_fans(context)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature range."""
        # Work on local copies first: the range is only applied once it is
        # valid, so a rejected call leaves the entity untouched.
        raw_low = kwargs.get("target_temp_low")
        raw_high = kwargs.get("target_temp_high")
        target_temp_low = float(raw_low) if raw_low is not None else self._target_temp_low
        target_temp_high = float(raw_high) if raw_high is not None else self._target_temp_high

        # The range must stay ordered: the low setpoint must not exceed the
        # high. (The service handler validates the values passed with the
        # call; this guards a value against the one already configured.)
        if target_temp_low > target_temp_high:
            raise ServiceValidationError("Invalid target temperature range: low setpoint must not exceed high setpoint")

        self._target_temp_low = target_temp_low
        self._target_temp_high = target_temp_high

        # The range survives restarts automatically: the restore state
        # machinery persists it (native values) in extra_restore_state_data
        # and async_added_to_hass restores it on the next setup.

        # Temperature change affects fan speed, so recalculate. Service
        # calls set the entity's context to the caller's context; use it as
        # the parent so the trace links the caller to the fans.
        parent_id = self._context.id if self._context is not None else None
        context = self._new_trigger_context(parent_id=parent_id)
        self._control_fans(context)
