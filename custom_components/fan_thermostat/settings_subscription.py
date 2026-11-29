"""State-change subscription for a settings entity that survives renames.

Settings entities (the retrigger, motion-timeout and override-time numbers,
the temperature-operation select) are plain custom-integration entities, so
renaming one in the entity registry removes and re-adds it. A state-change
track registered against the entity_id at subscribe time would fire exactly
once - the removal event with ``new_state=None`` - and then go stale: the
thermostat would silently stop reacting to changes to that setting.

``unique_id`` is stable across renames, so the current entity_id is
re-resolved from the registry per event and the track is re-established
against the new id. Removal and re-add events are not genuine value changes:
the re-add is ignored, while a genuine removal (disabled or deleted) still
runs one pass so the settings fall back to their configured defaults.
"""

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_track_state_change_event

from .const import DOMAIN
from .controller import platform_for, unique_id_for


class SettingsSubscription:
    """Subscribe to a settings entity's state changes, re-resolving its entity_id.

    One instance manages the track for a single settings key of a config
    entry. Call :meth:`cancel` to tear the track down (it is also cancelled
    automatically when the owning entity is removed).
    """

    def __init__(
        self,
        owner: Entity,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        key: str,
        on_change: Callable[[], None],
    ) -> None:
        """Subscribe to the settings entity for ``key``.

        ``on_change`` is called on genuine value changes of the resolved
        entity, and once when the entity is genuinely removed (disabled or
        deleted) so the settings fall back to their configured defaults.
        The re-add event that follows a registry rename is ignored.
        """
        self._owner = owner
        self._hass = hass
        self._config_entry = config_entry
        self._key = key
        self._on_change = on_change
        self._tracked_id: str | None = None
        self._cancel: Callable[[], None] | None = None
        self._dead = False
        owner.async_on_remove(self.cancel)
        self._sync()

    def _resolve(self) -> str | None:
        """Return the current entity_id for this settings key."""
        registry = er.async_get(self._hass)
        return registry.async_get_entity_id(
            platform_for(self._key), DOMAIN, unique_id_for(self._config_entry, self._key)
        )

    def _running_unload_teardown(self) -> bool:
        """Return True while the config entry is being unloaded."""
        entry = self._hass.config_entries.async_get_entry(self._config_entry.entry_id)
        return entry is not None and entry.state is not ConfigEntryState.LOADED

    def _cancel_track(self) -> None:
        if self._cancel is not None:
            self._cancel()
            self._cancel = None

    def _sync(self) -> None:
        """(Re-)establish the track against the current entity_id."""
        if self._dead:
            return
        current = self._resolve()
        if current == self._tracked_id and self._cancel is not None:
            return
        self._cancel_track()
        self._tracked_id = current
        if current is None:
            return

        @callback
        def _on_state_changed(event: Event[EventStateChangedData]) -> None:
            # Re-resolve per event: the track was created for the entity_id
            # at subscribe time, which may be stale by now.
            current_id = self._resolve()
            if current_id != self._tracked_id:
                # The entity was renamed or deleted from the registry. The
                # track was registered against the old id; re-establish and
                # re-arm the subscription if the entity still exists.
                self._sync()
                if current_id is not None:
                    return
                # Genuinely deleted: the settings fall back to defaults, so
                # run one pass.
                if self._running_unload_teardown():
                    return
                self._on_change()
                return
            # Fresh-add state write of a re-added entity (the write follows
            # a registry rename): not a genuine value change.
            if event.data.get("old_state") is None:
                return
            if event.data.get("new_state") is None:
                # The entity was removed (disabled, deleted or unloaded):
                # the setting falls back to its configured default, so run
                # one pass - unless teardown is in flight.
                if self._running_unload_teardown():
                    return
                self._on_change()
                return
            self._on_change()

        self._cancel = async_track_state_change_event(self._hass, {current}, _on_state_changed)

    def cancel(self) -> None:
        """Tear the track down. Idempotent; also runs when the owner is removed."""
        if self._dead:
            return
        self._dead = True
        self._cancel_track()
