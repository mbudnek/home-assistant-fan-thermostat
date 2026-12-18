"""Timer list platform for the Fan Thermostat manual override.

The manual override is owned by a dedicated timer list entity. The timer is
the single source of truth for the override state: on/off, the countdown and
the persisted end time. The switch entity is only a facade - it keeps the
override visible and forwards user actions (turn on/off) to this entity.

The list holds exactly one timer: the manual override timer. The public
timer_list API is intentionally limited: creating a timer (with any duration)
starts or replaces the override, pausing/resuming freezes/resumes the
countdown, adding or subtracting time re-arms the countdown, and cancelling
or removing the timer exits the override. ``finish_timer`` is blocked. The
name is retained for display only - it never affects the duration or the
restore path. ``get_timers`` and the websocket API stay available read-only.

Automatic manual override (external change detected, or the switch turned on)
still arms the timer for the configured ``manual_override_time`` through
:meth:`enter`; only the create path accepts an arbitrary duration.

State restore: the override is restored with its persisted end time (extra
restore state data), re-arming only the time remaining at shutdown so the
override cannot outlive its original end time no matter how many restarts
happened in between. An override that expired while the instance was down is
not restored at all. When no end time was persisted the auto-expiry is
disabled, so the override is restored without a timer. A paused override is
restored as paused with the frozen remaining time.
"""

import dataclasses
import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.components.intent.timers import NO_TIMER_SUPPORT_RESPONSE
from homeassistant.components.timer_list import (
    InMemoryTimerListEntity,
    TimerItem,
    TimerListEntityFeature,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.components.timer_list.entity import TimerListEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.intent import IntentHandleError
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util
from homeassistant.util import ulid as ulid_util

from .const import get_device_info
from .controller import (
    KEY_MANUAL_OVERRIDE_TIME,
    KEY_MANUAL_OVERRIDE_TIMER,
    get_controller,
    number_setting,
)

_LOGGER = logging.getLogger(__name__)


class _OverrideEndData(ExtraStoredData):
    """Extra stored data for the manual override timer.

    Persists the time at which a running override expires (and, for a paused
    override, the frozen remaining time) so a restart can re-enable the
    override with the same end time instead of re-deriving it from a freshly
    written last_changed. The display-only timer name is persisted too, so a
    restored timer shows the same name in the UI.
    """

    def __init__(
        self,
        *,
        end: datetime | None,
        paused_remaining: timedelta | None,
        name: str | None,
    ) -> None:
        """Initialize the data with the persisted end time or frozen remaining time."""
        self._end = end
        self._paused_remaining = paused_remaining
        self._name = name

    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        data: dict[str, Any] = {}
        if self._name:
            data["name"] = self._name
        if self._end is not None:
            data["override_end"] = self._end.isoformat()
        if self._paused_remaining is not None:
            data["paused_remaining_seconds"] = self._paused_remaining.total_seconds()
        return data


@dataclasses.dataclass(frozen=True)
class _StoredOverrideData:
    """Parsed extra restore state data for the manual override."""

    end: datetime | None = None
    paused_remaining: timedelta | None = None
    name: str | None = None


def _stored_override_data(extra_data: ExtraStoredData | None) -> _StoredOverrideData:
    """Parse the persisted override state from restored extra data."""
    if extra_data is None:
        return _StoredOverrideData()
    try:
        raw = extra_data.as_dict()
    except Exception:
        return _StoredOverrideData()

    end: datetime | None = None
    raw_end = raw.get("override_end")
    if isinstance(raw_end, str):
        parsed = dt_util.parse_datetime(raw_end)
        if parsed is not None:
            end = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)

    name: str | None = None
    raw_name = raw.get("name")
    if isinstance(raw_name, str) and raw_name:
        name = raw_name

    paused_remaining: timedelta | None = None
    raw_remaining = raw.get("paused_remaining_seconds")
    if isinstance(raw_remaining, (int, float)) and not isinstance(raw_remaining, bool):
        paused_remaining = timedelta(seconds=raw_remaining)

    return _StoredOverrideData(end=end, paused_remaining=paused_remaining, name=name)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fan Thermostat manual override timer list."""
    name: str = config_entry.data["name"]

    entity = FanThermostatManualOverrideTimer(
        config_entry=config_entry,
        name=name,
    )
    async_add_entities([entity])


class FanThermostatManualOverrideTimer(InMemoryTimerListEntity, RestoreEntity):
    """The timer list that owns the manual override state.

    The list always holds at most one timer: the manual override timer. The
    public API is limited on purpose - creating a timer (with any duration)
    starts or replaces the override, pausing/resuming freezes/resumes the
    countdown, adding or subtracting time re-arms the countdown, and cancelling
    or removing the timer exits the override. ``finish_timer`` stays blocked.
    The user-supplied name is retained for display only and never affects the
    duration, the expiry or the restore path. Automatic override (external
    change detection or the switch) arms the timer for the configured
    ``manual_override_time`` through :meth:`enter`.
    """

    # Only the operations the user is allowed to drive: set (create), pause,
    # resume, add/subtract, cancel, remove. Finishing the timer early is not
    # offered: it is equivalent to the natural expiry and covered by cancel.
    _attr_supported_features = (
        TimerListEntityFeature.CREATE_TIMER
        | TimerListEntityFeature.PAUSE_TIMER
        | TimerListEntityFeature.CANCEL_TIMER
        | TimerListEntityFeature.REMOVE_TIMER
        | TimerListEntityFeature.ADD_TIME
    )
    _attr_has_entity_name = True
    _attr_translation_key = "manual_override"
    # Fully push-driven; the entity schedules its own countdown.
    _attr_should_poll = False

    def __init__(
        self,
        config_entry: ConfigEntry,
        name: str,
    ) -> None:
        """Initialize the manual override timer list."""
        super().__init__()
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.unique_id}_override_timer"
        self._attr_device_info = get_device_info(config_entry, name)
        self._is_on = False
        self._override_end: datetime | None = None
        self._override_listeners: list[Callable[[bool, Context | None], None]] = []

    @property
    def is_on(self) -> bool:
        """Return true if the manual override is active."""
        return self._is_on

    @property
    def state(self) -> str:
        """Return the on/off state of the override.

        The base class reports the number of active timers, but this entity is
        a single on/off override: the switch facade mirrors this state and the
        restore path reads it, and in the indefinite (no timer) configuration
        the count would always read as 0.
        """
        return STATE_ON if self._is_on else STATE_OFF

    @property
    def _manual_override_time(self) -> int:
        """Return the current manual override time from the number entity.

        A disabled or missing number means auto-expiry is off.
        """
        return number_setting(self.hass, self._config_entry, KEY_MANUAL_OVERRIDE_TIME)

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """Return the persisted override state, or None when not active.

        A paused timer persists the frozen remaining time; a running one
        persists the effective end time; an indefinite override (no timer)
        persists nothing. The display-only timer name travels along with
        whichever of the two is persisted.
        """
        if not self._is_on:
            return None
        timer = self._active_timer()
        if timer is not None and timer.status == TimerStatus.PAUSED:
            if timer.paused_remaining is None:
                return None
            return _OverrideEndData(
                end=None,
                paused_remaining=timer.paused_remaining,
                name=timer.name,
            )
        if self._override_end is None:
            return None
        return _OverrideEndData(
            end=self._override_end,
            paused_remaining=None,
            name=timer.name if timer is not None else None,
        )

    # ------------------------------------------------------------------
    # Override-change listeners (drive the switch facade)
    # ------------------------------------------------------------------

    @callback
    def add_override_listener(self, listener: Callable[[bool, Context | None], None]) -> CALLBACK_TYPE:
        """Subscribe to override state transitions.

        Returns an unsubscribe callback. Listeners are called with the new
        active state and the context of the transition (or None).
        """
        self._override_listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._override_listeners:
                self._override_listeners.remove(listener)

        return remove

    def _notify_override_listeners(self, active: bool, context: Context | None = None) -> None:
        """Notify override listeners of a state transition."""
        for listener in list(self._override_listeners):
            listener(active, context)

    # ------------------------------------------------------------------
    # Public API
    # --------------------------------------------------------------------
    # Only the operations the user is allowed to drive are exposed. Everything
    # else stays blocked so the countdown can never diverge from the override
    # owned here. The voice assistant calls these methods directly (it does
    # not check supported_features), so a blocked operation raises
    # IntentHandleError with the no_timer_support response key rather than
    # mutating internal state. Internal transitions (enter/exit, the restore
    # path and the setting-change handler) call the base machinery directly.

    async def async_create_timer(self, *, name: str | None, duration: timedelta) -> str:
        """Start or replace the manual override timer.

        Creating a timer starts the override (turning it on if it was off)
        with the given duration, replacing any existing timer - the list always
        holds at most one timer. An optional name is retained on the item for
        display only and never affects the duration or the restore path.
        """
        seconds = duration.total_seconds()
        if seconds <= 0:
            raise ServiceValidationError("Timer duration must be positive")
        timer = self._start_override(seconds, name, self._context)
        assert timer is not None
        return timer.timer_id

    async def async_pause_timer(self, timer_id: str) -> None:
        """Pause the override timer, freezing the time left on it."""
        timer = self._get_timer(timer_id)
        if timer.status != TimerStatus.ACTIVE:
            return
        timer.paused_remaining = timer.remaining_at(dt_util.utcnow())
        timer.finishes_at = None
        timer.status = TimerStatus.PAUSED
        self._unschedule(timer_id)
        # No running timer: restore the frozen remaining instead of an end time.
        self._override_end = None
        self._notify(TimerListEventType.PAUSED, timer)

    async def async_unpause_timer(self, timer_id: str) -> None:
        """Resume a paused override timer, counting down again."""
        timer = self._get_timer(timer_id)
        if timer.status != TimerStatus.PAUSED or timer.paused_remaining is None:
            return
        self._schedule(timer, dt_util.utcnow() + timer.paused_remaining)
        timer.paused_remaining = None
        timer.status = TimerStatus.ACTIVE
        self._override_end = timer.finishes_at
        self._notify(TimerListEventType.UNPAUSED, timer)

    async def async_cancel_timer(self, timer_id: str) -> None:
        """Cancel the override timer: exit the manual override."""
        self._get_timer(timer_id)
        self.exit(self._context)

    async def async_finish_timer(self, timer_id: str) -> None:
        """Finish a timer early. Blocked: this entity owns the override state."""
        raise IntentHandleError("Timer list does not support finishing timers", NO_TIMER_SUPPORT_RESPONSE)

    async def async_add_time(self, timer_id: str, duration: timedelta) -> None:
        """Add (or, with a negative duration, subtract) time on the timer.

        Reshaping the countdown never exits the override - except when the
        remaining time runs out, which is equivalent to the timer finishing
        naturally.
        """
        timer = self._get_timer(timer_id)
        if timer.status not in (TimerStatus.ACTIVE, TimerStatus.PAUSED) or not duration:
            return
        now = dt_util.utcnow()
        remaining = timer.remaining_at(now) + duration
        if remaining <= timedelta(0):
            self._archive(timer, TimerStatus.FINISHED)
            return
        if timer.status == TimerStatus.PAUSED:
            timer.paused_remaining = remaining
        else:
            self._schedule(timer, now + remaining)
            self._override_end = timer.finishes_at
        # Round up to whole seconds: the timer's sub-second age would otherwise
        # make the total fall short of what was asked for.
        timer.total_duration = max(
            timer.total_duration,
            timedelta(seconds=math.ceil(remaining.total_seconds())),
        )
        self._notify(TimerListEventType.TIME_CHANGED, timer, delta=duration)

    async def async_remove_timer(self, timer_id: str) -> None:
        """Remove the override timer: exit the manual override."""
        self._get_timer(timer_id)
        self.exit(self._context)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Keep this entity in place when its entity_id is renamed.

        The hook is the opt-in for the in-place rename path (custom integrations
        are removed and re-added otherwise), so the armed timer and the
        persisted override end time all persist across a rename; the restore
        cache is re-keyed by core. Nothing in this entity is keyed on its own
        entity_id, so there is nothing to re-register here.
        """
        super().async_entity_id_changed(old_entity_id)

    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        # Natural expiry clears the override: the archive emits a FINISHED
        # event and this listener reacts to it. Subscribe before the restore
        # so an override that expires while the instance is coming up cannot
        # slip past the listener.
        self.async_on_remove(self.async_subscribe_updates(self._handle_timer_event))
        controller = get_controller(self.hass, self._config_entry)
        try:
            await self._restore_override()
        finally:
            # The climate's first control pass runs once the timer is ready,
            # so the restored override is in place before the fans are
            # commanded. Mark the timer ready even if the restore raised so
            # the climate is never stuck waiting for it.
            if controller is not None:
                controller.register(KEY_MANUAL_OVERRIDE_TIMER, self)
        # Re-arm the timer when the override time changes. The number entity
        # owns the value; the timer only reflects it. The handler is registered
        # with the controller at the readiness gate, so the number entity is
        # guaranteed to be registered by then (platforms set up concurrently).
        if controller is not None:
            controller.add_startup_callback(self._register_override_time_handler)

    async def async_will_remove_from_hass(self) -> None:
        """When entity will be removed from hass."""
        await super().async_will_remove_from_hass()
        # Drop the startup callback and the setting handler: they reference
        # this entity and must not keep it alive or act on its behalf after
        # removal. The entity's own state (is_on / override_end) is left
        # intact so the restore cache picks up the override on the next start.
        controller = get_controller(self.hass, self._config_entry)
        if controller is not None:
            controller.remove_startup_callback(self._register_override_time_handler)
            controller.remove_setting_handler(KEY_MANUAL_OVERRIDE_TIME, self._handle_override_time_changed)
            controller.unregister(KEY_MANUAL_OVERRIDE_TIMER)

    # ------------------------------------------------------------------
    # Restore
    # ------------------------------------------------------------------

    def _handle_timer_event(self, event: TimerListEvent) -> None:
        """React to a natural expiry by clearing the override."""
        _LOGGER.debug("timer_list_event type=%s is_on=%s", event.event_type, self._is_on)
        if event.event_type == TimerListEventType.FINISHED and self._is_on:
            self.exit()

    async def _restore_override(self) -> None:
        """Restore the manual override from the last state.

        If the override was on at shutdown, restore it and re-arm the timer.
        The persisted end time is honored exactly - the override is re-enabled
        with that same end time, so it must not outlive the configured
        duration no matter how many restarts happened in between. Only the
        time remaining at restart is re-armed and an override that already
        expired while the instance was down is not restored at all. When no
        end time is persisted the auto-expiry is disabled, so the override is
        restored without a timer. An override that was paused at shutdown is
        restored as paused with the frozen remaining time. The climate entity
        queries this entity's state for its control passes, so it picks up the
        restored override automatically.
        """
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state != STATE_ON:
            _LOGGER.debug("override_restore: nothing to restore")
            return

        stored = _stored_override_data(await self.async_get_last_extra_data())
        now = dt_util.utcnow()

        if stored.paused_remaining is not None:
            # The override was paused at shutdown: restore the timer frozen,
            # not running. A frozen remaining time at or below zero means the
            # override expired while the instance was down.
            if stored.paused_remaining <= timedelta(0):
                _LOGGER.debug("override_restore: paused override expired while down; not restored")
                return
            self._is_on = True
            timer = self._new_timer(now, stored.paused_remaining, name=stored.name)
            timer.status = TimerStatus.PAUSED
            timer.paused_remaining = stored.paused_remaining
            self._override_end = None
            _LOGGER.debug("override_restore: restored paused override remaining=%s", stored.paused_remaining)
            self._notify_climate()
            self._notify_override_listeners(True, None)
            return

        if stored.end is None:
            # Auto-expiry disabled: restore the override without a timer.
            _LOGGER.debug("override_restore: restored without expiry (no end time persisted)")
            self._is_on = True
            self._notify_climate()
            self._notify_override_listeners(True, None)
            return

        remaining = (stored.end - now).total_seconds()
        if remaining <= 0:
            # The override expired while the instance was down: do not restore it.
            _LOGGER.debug("override_restore: override expired while down; not restored")
            return
        self._is_on = True
        timer = self._new_timer(now, timedelta(seconds=remaining), name=stored.name)
        self._schedule(timer, stored.end)
        self._override_end = stored.end
        _LOGGER.debug("override_restore: restored override ending at %s", stored.end)
        self._notify_climate()
        self._notify_override_listeners(True, None)

    # ------------------------------------------------------------------
    # Override transitions (driven by the climate and the internal paths)
    # ------------------------------------------------------------------

    def enter(self, context: Context | None = None) -> None:
        """Enter manual override: record the override and arm the timer.

        ``context``, when given, is the context of the event that caused the
        override (e.g. an external fan/switch change). It is attached to the
        state write before it is written, so the Activity details trace
        renders the visible override transition as caused by that event -
        keeping the same provenance (context id) as the originating change.
        """
        if self._is_on:
            _LOGGER.debug("override_enter_ignored reason=already_on")
            return
        _LOGGER.debug(
            "override_enter duration=%s ctx=%s",
            self._manual_override_time,
            context.id if context is not None else None,
        )
        self._start_override(self._manual_override_time, None, context)

    @callback
    def _start_override(self, duration: float, name: str | None, context: Context | None) -> TimerItem | None:
        """Start the override with a fixed duration, replacing any existing timer.

        The persisted end time follows the duration: the override cannot
        outlive its original end time no matter how many restarts happened in
        between. ``duration`` <= 0 disables auto-expiry and leaves the override
        on without a timer. Returns the created timer, or None when the override
        was started indefinitely.
        """
        _LOGGER.debug("override_start duration=%s name=%s", duration, name)
        if context is not None:
            self.async_set_context(context)
        self._is_on = True
        self._delete_all_timers()
        if duration <= 0:
            self._override_end = None
            self.async_write_ha_state()
            self._notify_climate()
            self._notify_override_listeners(True, self._context)
            return None
        now = dt_util.utcnow()
        self._override_end = now + timedelta(seconds=duration)
        timer = self._new_timer(now, timedelta(seconds=duration), name=name)
        self._schedule(timer, self._override_end)
        self._notify(TimerListEventType.CREATED, timer)
        self.async_write_ha_state()
        self._notify_climate()
        self._notify_override_listeners(True, self._context)
        return timer

    def exit(self, context: Context | None = None) -> None:
        """Exit manual override: clear the override and resume automatic control.

        ``context``, when given, is the context of the event that cleared the
        override (e.g. the user's turn-off action): it is attached to the
        state write so the Activity details trace links the fan changes to
        that event. When omitted (natural expiry) the context already on the
        entity (or None once it has gone stale) is kept, so an expired
        override produces a fresh context.
        """
        if not self._is_on:
            _LOGGER.debug("override_exit_ignored reason=not_on")
            return
        _LOGGER.debug("override_exit ctx=%s", context.id if context is not None else None)
        if context is not None:
            self.async_set_context(context)
        self._is_on = False
        self._override_end = None
        self._delete_all_timers()
        self.async_write_ha_state()
        self._notify_climate()
        self._notify_override_listeners(False, self._context)

    # ------------------------------------------------------------------
    # Manual override time changes
    # ------------------------------------------------------------------

    def _register_override_time_handler(self) -> None:
        """Register a handler to react to genuine changes/removals of the override time.

        The number entity owns the configured time; a genuine change must
        re-arm or cancel the timer here. The entity pushes genuine changes and
        removals to the controller, so the timer does not need to track the
        entity itself - and a registry rename of the number entity cannot
        leave a stale track behind.
        """
        controller = get_controller(self.hass, self._config_entry)
        if controller is None:
            return
        controller.add_setting_handler(KEY_MANUAL_OVERRIDE_TIME, self._handle_override_time_changed)

    @callback
    def _handle_override_time_changed(self) -> None:
        """Re-arm (or start/stop) the timer with the current configured time."""
        if not self._is_on:
            return
        now = dt_util.utcnow()
        new_duration = self._manual_override_time
        active = self._active_timer()

        if active is not None and active.status == TimerStatus.PAUSED:
            # A paused timer keeps its frozen remaining time: the setting only
            # applies when auto-expiry is disabled, in which case the timer is
            # dropped and the override stays on indefinitely.
            if new_duration > 0:
                return
            self._delete_all_timers()
            self._override_end = None
            self.async_write_ha_state()
            return

        if new_duration <= 0:
            # Auto-expiry disabled: drop the timer; the override stays on.
            self._delete_all_timers()
            self._override_end = None
            self.async_write_ha_state()
            return

        end = now + timedelta(seconds=new_duration)
        if active is not None:
            remaining_before = active.remaining_at(now)
            self._schedule(active, end)
            # The total is only ever raised, never lowered.
            active.total_duration = max(active.total_duration, timedelta(seconds=new_duration))
            self._override_end = end
            self._notify(
                TimerListEventType.TIME_CHANGED,
                active,
                delta=timedelta(seconds=new_duration) - remaining_before,
            )
        else:
            # The timer is created by this change (indefinite -> timed).
            timer = self._new_timer(now, timedelta(seconds=new_duration))
            self._schedule(timer, end)
            self._override_end = end
            self._notify(TimerListEventType.CREATED, timer)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _new_timer(self, now: datetime, duration: timedelta, name: str | None = None) -> TimerItem:
        """Create and register an internal active timer for ``duration``."""
        timer = TimerItem(
            timer_id=ulid_util.ulid_now(),
            name=name,
            status=TimerStatus.ACTIVE,
            created_duration=duration,
            created_at=now,
        )
        self._timers[timer.timer_id] = timer
        return timer

    def _active_timer(self) -> TimerItem | None:
        """Return the internal timer if it is active or paused (or None)."""
        for timer in self._timers.values():
            if timer.status in (TimerStatus.ACTIVE, TimerStatus.PAUSED):
                return timer
        return None

    def _delete_all_timers(self) -> None:
        """Delete every internal timer, unscheduling and emitting REMOVED for each."""
        for timer in list(self._timers.values()):
            self._unschedule(timer.timer_id)
            del self._timers[timer.timer_id]
            self._notify(TimerListEventType.REMOVED, timer)

    def _notify_climate(self) -> None:
        """Push the override state to the climate entity.

        The timer's own current context (as written in the state change just
        above) is passed along: on the exit path it is what the climate should
        parent the resumed control pass to, so the trace links the fan changes
        to the event that cleared the override. The context is read after the
        state write, so a stale one has already been dropped there and the
        pass falls back to a fresh context.
        """
        controller = get_controller(self.hass, self._config_entry)
        if controller is None or controller.climate is None:
            return
        controller.climate._on_override_changed(self._is_on, self._context)
