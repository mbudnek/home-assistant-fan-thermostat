"""Config flow for the Fan Thermostat integration."""

import logging
from typing import Any

import probatio
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    Selector,
)

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _create_entity_selector(domain_filter: str | None = None) -> Selector[EntitySelectorConfig]:
    """Create a multi-entity selector with an optional domain filter."""
    config = EntitySelectorConfig(multiple=True)
    if domain_filter:
        config["domain"] = domain_filter
    return EntitySelector(config)


class FanThermostatConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Fan Thermostat."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=self._get_schema(),
            )

        # Validate inputs
        errors: dict[str, str] = {}

        name = user_input.get("name", "").strip()
        if not name:
            errors["name"] = "name_required"

        temperature_sensors = user_input.get("temperature_sensors", [])
        if not temperature_sensors:
            errors["base"] = "no_temp_sensors"

        fan_controllers = user_input.get("fan_controllers", [])
        switches = user_input.get("switches", [])
        if not fan_controllers and not switches:
            errors["base"] = "no_fan_or_switch"

        if errors:
            return self.async_show_form(
                step_id="user",
                data_schema=self._get_schema(user_input),
                errors=errors,
            )

        # Use the name as the unique ID so duplicate names are detected by the
        # standard config-entry uniqueness check.
        await self.async_set_unique_id(name)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=name,
            data={
                **user_input,
                "name": name,
            },
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle reconfiguration of the devices an existing thermostat uses.

        Only the device lists (temperature sensors, fan controllers, motion
        sensors, switches) are editable here; the name is intentionally not
        part of the form because the unique ID and the device identifier are
        derived from it.
        """
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self._get_reconfigure_schema(reconfigure_entry),
                description_placeholders={"name": reconfigure_entry.title},
            )

        # Validate inputs
        errors: dict[str, str] = {}

        temperature_sensors = user_input.get("temperature_sensors", [])
        if not temperature_sensors:
            errors["base"] = "no_temp_sensors"

        fan_controllers = user_input.get("fan_controllers", [])
        switches = user_input.get("switches", [])
        if not fan_controllers and not switches:
            errors["base"] = "no_fan_or_switch"

        if errors:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self._get_reconfigure_schema(reconfigure_entry, user_input),
                errors=errors,
                description_placeholders={"name": reconfigure_entry.title},
            )

        # Keep the name (and unique ID) unchanged; replace only the device lists.
        return self.async_update_reload_and_abort(
            reconfigure_entry,
            data={
                **reconfigure_entry.data,
                "temperature_sensors": temperature_sensors,
                "fan_controllers": fan_controllers,
                "motion_sensors": user_input.get("motion_sensors", []),
                "switches": switches,
            },
            reload_even_if_entry_is_unchanged=False,
        )

    def _get_schema(self, submitted: dict[str, Any] | None = None) -> probatio.Schema:
        """Get the schema for the user step, pre-filled with submitted values.

        The suggested values come from the user's submission while re-rendering
        after a validation error, so entered values are not lost.
        """
        schema = probatio.Schema(
            {
                probatio.Required("name"): str,
                **self._device_schema().schema,
            }
        )
        if not submitted:
            return schema
        return self.add_suggested_values_to_schema(
            schema,
            {
                key: value
                for key, value in submitted.items()
                if key in ("name", "temperature_sensors", "fan_controllers", "motion_sensors", "switches")
            },
        )

    def _device_schema(self) -> probatio.Schema:
        """Schema for the device lists, shared by the user and reconfigure steps."""
        return probatio.Schema(
            {
                probatio.Required("temperature_sensors"): _create_entity_selector("sensor"),
                probatio.Optional("fan_controllers"): _create_entity_selector("fan"),
                probatio.Optional("motion_sensors"): _create_entity_selector("binary_sensor"),
                probatio.Optional("switches"): _create_entity_selector("switch"),
            }
        )

    def _get_reconfigure_schema(
        self,
        entry: ConfigEntry,
        submitted: dict[str, Any] | None = None,
    ) -> probatio.Schema:
        """Get the schema for the reconfigure step, pre-filled with current values.

        The suggested values come from the user's submission while re-rendering
        after a validation error, and from the entry otherwise.
        """
        suggested = submitted or {
            "temperature_sensors": entry.data.get("temperature_sensors", []),
            "fan_controllers": entry.data.get("fan_controllers", []),
            "motion_sensors": entry.data.get("motion_sensors", []),
            "switches": entry.data.get("switches", []),
        }
        return self.add_suggested_values_to_schema(
            self._device_schema(),
            {
                key: value
                for key, value in suggested.items()
                if key in ("temperature_sensors", "fan_controllers", "motion_sensors", "switches")
            },
        )
