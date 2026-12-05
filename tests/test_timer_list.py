"""Tests for the Fan Thermostat manual override timer list platform."""

from datetime import timedelta
from typing import Any, cast

import pytest
from homeassistant.components.timer_list import DOMAIN as TIMER_LIST_DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceNotSupported, ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.fan_thermostat.const import DOMAIN
from custom_components.fan_thermostat.timer_list import FanThermostatManualOverrideTimer

from . import set_number_value, setup_integration

T_ENTITY_ID = "timer_list.bedroom_fan_thermostat_manual_override"
S_ENTITY_ID = "switch.bedroom_fan_thermostat_manual_override"


def _timer_handle(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> FanThermostatManualOverrideTimer:
    controller = hass.data[DOMAIN][mock_config_entry.entry_id]
    handle = controller.timer_handle()
    assert handle is not None
    return handle


def _service_result(response: Any) -> dict[str, Any]:
    """Narrow the wrapped entity service response to the actual payload."""
    assert isinstance(response, dict) and T_ENTITY_ID in response
    return cast(dict[str, Any], response[T_ENTITY_ID])


async def _create_timer(hass: HomeAssistant, duration: int, **kwargs: str) -> dict[str, Any]:
    """Create an override timer through the timer_list service."""
    data: dict[str, Any] = {"entity_id": T_ENTITY_ID, "duration": duration}
    if "name" in kwargs:
        data["name"] = kwargs["name"]
    response = await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "create_timer",
        data,
        blocking=True,
        return_response=True,
    )
    return _service_result(response)


async def test_create_timer_starts_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Creating a timer starts the override with a fixed duration."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300, name="test")
    assert response is not None
    assert isinstance(response.get("timer_id"), str)

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    timers = timer.timers
    assert len(timers) == 1
    assert timers[0].name == "test"
    assert timers[0].status.value == "active"
    assert timers[0].total_duration == timedelta(seconds=300)

    # The visible facade mirrors the override.
    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_ON

    # The persisted end time follows the created duration.
    data = timer.extra_restore_state_data
    assert data is not None
    end_raw = data.as_dict()["override_end"]
    assert isinstance(end_raw, str)
    end = dt_util.parse_datetime(end_raw)
    assert end is not None
    assert end > dt_util.utcnow()


async def test_create_timer_replaces_existing_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Creating a timer while the override is on replaces the existing timer."""
    await setup_integration(hass, mock_config_entry)

    # Turn on via the switch: the configured number (0 = auto-expiry off) means
    # no timer, so use a create first to have a running timer.
    response = await _create_timer(hass, 300)
    old_id = response["timer_id"]
    assert _timer_handle(hass, mock_config_entry).timers[0].timer_id == old_id

    response2 = await _create_timer(hass, 600, name="replacement")
    assert response2["timer_id"] != old_id

    timer = _timer_handle(hass, mock_config_entry)
    timers = timer.timers
    # Exactly one timer survives: the new one.
    assert len(timers) == 1
    assert timers[0].timer_id == response2["timer_id"]
    assert timers[0].name == "replacement"
    assert timer.is_on is True

    # The persisted end time follows the replacement duration.
    data = timer.extra_restore_state_data
    assert data is not None
    end_raw = data.as_dict()["override_end"]
    assert isinstance(end_raw, str)
    end = dt_util.parse_datetime(end_raw)
    assert end is not None
    assert (end - dt_util.utcnow()).total_seconds() <= 601


async def test_create_timer_with_different_name_replaces_old_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A new timer with a different name replaces the old one (one timer ever)."""
    await setup_integration(hass, mock_config_entry)

    await _create_timer(hass, 300, name="old name")
    await _create_timer(hass, 120, name="new name")

    timer = _timer_handle(hass, mock_config_entry)
    assert len(timer.timers) == 1
    assert timer.timers[0].name == "new name"


async def test_create_timer_while_paused_replaces_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Creating a timer while the override is paused replaces the paused timer."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    timer_id = response["timer_id"]
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": timer_id},
        blocking=True,
    )

    response2 = await _create_timer(hass, 120)
    assert response2["timer_id"] != timer_id

    timer = _timer_handle(hass, mock_config_entry)
    assert len(timer.timers) == 1
    assert timer.timers[0].status.value == "active"
    assert timer.timers[0].timer_id == response2["timer_id"]
    # The persisted end time follows the new duration; the frozen remaining is gone.
    data = timer.extra_restore_state_data
    assert data is not None
    assert data.as_dict().get("paused_remaining_seconds") is None


async def test_pause_freezes_remaining_and_keeps_override_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Pausing the override timer freezes the remaining time; the switch stays on."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    assert len(timer.timers) == 1
    paused = timer.timers[0]
    assert paused.status.value == "paused"
    assert paused.paused_remaining is not None
    assert paused.paused_remaining > timedelta(seconds=250)
    assert paused.finishes_at is None

    # Override state is on; the facade mirrors it.
    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_ON

    # The persisted state is the frozen remaining time, not an end time.
    data = timer.extra_restore_state_data
    assert data is not None
    assert data.as_dict()["paused_remaining_seconds"] > 250
    assert data.as_dict().get("override_end") is None


async def test_unpause_resumes_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Unpausing a timer resumes the countdown from the frozen remaining time."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    timer_id = response["timer_id"]
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": timer_id},
        blocking=True,
    )
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "unpause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": timer_id},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    timers = timer.timers
    assert len(timers) == 1
    assert timers[0].status.value == "active"
    assert timers[0].paused_remaining is None
    assert timers[0].finishes_at is not None
    assert timers[0].finishes_at > dt_util.utcnow()

    data = timer.extra_restore_state_data
    assert data is not None
    assert data.as_dict().get("paused_remaining_seconds") is None
    assert data.as_dict().get("override_end") is not None


async def test_paused_override_restored_as_paused_after_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A paused override is restored as paused with the frozen remaining time."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300, name="frozen")
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
        blocking=True,
    )
    timer = _timer_handle(hass, mock_config_entry)
    frozen = timer.timers[0].paused_remaining
    assert frozen is not None
    assert frozen > timedelta(seconds=250)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    timers = timer.timers
    assert len(timers) == 1
    assert timers[0].status.value == "paused"
    assert timers[0].paused_remaining is not None
    # The frozen remaining time survives the restart (not the full 300s).
    assert timers[0].paused_remaining < timedelta(seconds=300)
    assert timers[0].name == "frozen"

    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_ON


async def test_cancel_timer_exits_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Cancelling the timer exits the override and clears the list."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "cancel_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is False
    assert timer.timers == []

    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_remove_timer_exits_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Removing the timer exits the override and clears the list."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "remove_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is False
    assert timer.timers == []

    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_setting_change_while_paused_keeps_paused_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Changing the configured time while paused leaves the frozen timer alone."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
        blocking=True,
    )
    timer = _timer_handle(hass, mock_config_entry)
    frozen = timer.timers[0].paused_remaining
    assert frozen is not None

    # A bigger configured time must not overwrite the frozen remaining time.
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 600)

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    assert len(timer.timers) == 1
    assert timer.timers[0].status.value == "paused"
    assert timer.timers[0].paused_remaining == frozen


async def test_setting_change_to_zero_while_paused_drops_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Setting the configured time to zero while paused drops the timer, keeps the override on."""
    await setup_integration(hass, mock_config_entry)

    # Configure a non-zero override time first (genuine change from the default 0).
    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 300)

    response = await _create_timer(hass, 300)
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
        blocking=True,
    )

    await set_number_value(hass, "number.bedroom_fan_thermostat_manual_override_time", 0)

    timer = _timer_handle(hass, mock_config_entry)
    # The timer is gone; the override stays on indefinitely.
    assert timer.is_on is True
    assert timer.timers == []
    assert timer.extra_restore_state_data is None

    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_ON


async def test_add_time_extends_active_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Adding time to a running timer re-arms it with the longer duration."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    timer_id = response["timer_id"]

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "add_time",
        {"entity_id": T_ENTITY_ID, "timer_id": timer_id, "duration": 120},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    timers = timer.timers
    assert len(timers) == 1
    assert timers[0].status.value == "active"
    assert timers[0].finishes_at is not None
    # The new finish time is roughly now + 420s, not now + 300s.
    remaining = (timers[0].finishes_at - dt_util.utcnow()).total_seconds()
    assert remaining > 400
    # The total is raised, never lowered.
    assert timers[0].total_duration >= timedelta(seconds=420)

    # The persisted end time points at the extended finish time.
    data = timer.extra_restore_state_data
    assert data is not None
    end_raw = data.as_dict()["override_end"]
    assert isinstance(end_raw, str)
    end = dt_util.parse_datetime(end_raw)
    assert end is not None
    assert (end - dt_util.utcnow()).total_seconds() > 400


async def test_add_time_to_paused_timer_grows_remaining(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Adding time to a paused timer grows the frozen remaining time."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)
    timer_id = response["timer_id"]
    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "pause_timer",
        {"entity_id": T_ENTITY_ID, "timer_id": timer_id},
        blocking=True,
    )

    before = _timer_handle(hass, mock_config_entry).timers[0].paused_remaining
    assert before is not None

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "add_time",
        {"entity_id": T_ENTITY_ID, "timer_id": timer_id, "duration": 60},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.timers[0].status.value == "paused"
    after = timer.timers[0].paused_remaining
    assert after is not None
    assert after >= before + timedelta(seconds=59)


async def test_subtract_past_zero_exits_override(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Subtracting more time than the timer holds finishes it and exits the override."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 60)

    await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "subtract_time",
        {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"], "duration": 120},
        blocking=True,
    )

    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is False
    assert timer.timers == []

    switch_state = hass.states.get(S_ENTITY_ID)
    assert switch_state is not None
    assert switch_state.state == STATE_OFF


async def test_finish_timer_blocked(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Finishing the timer early is not offered: the service is gated off."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300)

    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            TIMER_LIST_DOMAIN,
            "finish_timer",
            {"entity_id": T_ENTITY_ID, "timer_id": response["timer_id"]},
            blocking=True,
        )

    # The override is untouched.
    timer = _timer_handle(hass, mock_config_entry)
    assert timer.is_on is True
    assert len(timer.timers) == 1


async def test_create_timer_rejects_non_positive_duration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A non-positive duration is rejected before anything is mutated."""
    await setup_integration(hass, mock_config_entry)

    timer = _timer_handle(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError):
        await timer.async_create_timer(name=None, duration=timedelta(0))

    # The override never turned on.
    assert timer.is_on is False
    assert timer.timers == []


async def test_unknown_timer_id_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An unknown timer id raises instead of mutating state."""
    await setup_integration(hass, mock_config_entry)

    timer = _timer_handle(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError):
        await timer.async_pause_timer("nonexistent-timer-id")

    with pytest.raises(ServiceValidationError):
        await timer.async_add_time("nonexistent-timer-id", timedelta(seconds=30))


async def test_get_timers_lists_the_override_timer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The read-only get_timers service reports the override timer with its name."""
    await setup_integration(hass, mock_config_entry)

    response = await _create_timer(hass, 300, name="display me")

    result = await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        "get_timers",
        {"entity_id": T_ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    inner = _service_result(result)
    timers = cast(list[dict[str, Any]], inner["timers"])
    assert len(timers) == 1
    assert timers[0]["timer_id"] == response["timer_id"]
    assert timers[0]["name"] == "display me"
    assert timers[0]["status"] == "active"
