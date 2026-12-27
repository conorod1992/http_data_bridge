"""Sensor platform for HTTP Data Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    ATTR_VALUE,
    CONF_FIELDS,
    DOMAIN,
    FIELD_PLATFORM,
    FIELD_PRESET,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PLATFORM_SENSOR,
)
from .data import HttpDataBridgeManager, HttpDataBridgeRuntime
from .entity import HttpDataBridgeEntity
from .helpers import (
    converted_value,
    mapping_value_is_available,
    normalise_sensor_value,
    timestamp_value,
)
from .presets import PRESETS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors for every configured push-source subentry."""
    manager: HttpDataBridgeManager = entry.runtime_data

    manager.register_platform(async_add_entities, _entities)


def _entities(runtime: HttpDataBridgeRuntime) -> list[SensorEntity]:
    """Build sensors for one source."""
    entities: list[SensorEntity] = [
        HttpDataBridgeSensor(runtime, field)
        for field in runtime.config.get(CONF_FIELDS, [])
        if field.get(FIELD_PLATFORM) == PLATFORM_SENSOR
    ]
    entities.append(HttpDataBridgeLastReceivedSensor(runtime))
    return entities


class HttpDataBridgeSensor(HttpDataBridgeEntity, SensorEntity):
    """Represent one selected JSON value as a sensor."""

    _unrecorded_attributes = frozenset({ATTR_VALUE})

    def __init__(
        self,
        runtime: HttpDataBridgeRuntime,
        field: dict[str, Any],
    ) -> None:
        """Initialize sensor."""
        super().__init__(runtime, field)
        self._store_in_attribute = bool(field.get(FIELD_STORE_IN_ATTRIBUTE, False))
        unit = field.get(FIELD_UNIT)

        if self._store_in_attribute or field.get(FIELD_PRESET) == "timestamp":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif unit:
            self._attr_native_unit_of_measurement = str(unit)
            if (preset := PRESETS.get(field.get(FIELD_PRESET))) and unit in preset.units:
                self._attr_device_class = preset.device_class
                self._attr_state_class = preset.state_class

    @property
    def available(self) -> bool:
        """Return whether a fresh HA-compatible value is present."""
        if not super().available:
            return False
        try:
            return mapping_value_is_available(self._field, self._value())
        except KeyError:
            return False

    @property
    def native_value(self):
        """Return the latest scalar value or receive time for attribute storage."""
        if self._store_in_attribute:
            times = (
                self._runtime.changed_at if self._runtime.config.get("changes_only")
                else self._runtime.field_times
            )
            return times.get(self._path, self._runtime.last_received)
        try:
            if self._field.get(FIELD_PRESET) == "timestamp":
                return timestamp_value(self._value())
            return normalise_sensor_value(converted_value(self._field, self._value()))
        except KeyError:
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the configured JSON value without recording it in Recorder."""
        if not self._store_in_attribute:
            return None
        try:
            return {ATTR_VALUE: self._value()}
        except KeyError:
            return None


class HttpDataBridgeLastReceivedSensor(SensorEntity):
    """Diagnostic timestamp for the last accepted webhook payload."""

    _attr_has_entity_name = True
    _attr_name = "Last received"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_should_poll = False

    def __init__(self, runtime: HttpDataBridgeRuntime) -> None:
        """Initialize diagnostic sensor."""
        self._runtime = runtime
        self._attr_unique_id = f"{runtime.source_id}:last_received"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.source_id)},
            name=runtime.subentry.title,
            manufacturer="HTTP Data Bridge",
            model="Push source",
        )

    @property
    def native_value(self):
        """Return the last receive time."""
        return self._runtime.last_received

    @property
    def available(self) -> bool:
        """Timestamp is available once a payload exists and the source is enabled."""
        return self._runtime.enabled and self._runtime.last_received is not None

    async def async_added_to_hass(self) -> None:
        """Subscribe to runtime updates."""
        self._runtime.track_entity(self)
        self.async_on_remove(
            self._runtime.async_add_listener(self._async_handle_runtime_update)
        )

    def _async_handle_runtime_update(self) -> None:
        """Write changed state."""
        self.async_write_ha_state()
