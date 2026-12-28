"""Shared entity base for HTTP Data Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import (
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_PRESET,
    PLATFORM_BINARY_SENSOR,
)
from .data import HttpDataBridgeRuntime


class HttpDataBridgeEntity(Entity):
    """Base class for entities backed by a push source."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        runtime: HttpDataBridgeRuntime,
        field: dict[str, Any],
    ) -> None:
        """Initialize the entity."""
        self._runtime = runtime
        self._field = field
        self._path = str(field[FIELD_PATH])

        self._attr_name = str(field[FIELD_NAME])
        self._attr_unique_id = f"{runtime.source_id}:{self._path}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.source_id)},
            name=runtime.subentry.title,
            manufacturer="HTTP Data Bridge",
            model="Push source",
        )

    @property
    def available(self) -> bool:
        """Return whether this selected value is fresh and present."""
        return self._runtime.field_fresh(self._path)

    def _value(self):
        """Return current selected value."""
        if self._path not in self._runtime.values:
            raise KeyError(self._path)
        return self._runtime.values[self._path]

    async def async_added_to_hass(self) -> None:
        """Subscribe to runtime updates."""
        self.bind_runtime(self._runtime)
        self.async_on_remove(lambda: self._unsubscribe())

    def can_transfer(self, fields: dict[str, dict[str, Any]]) -> bool:
        """Diagnostics follow the source, mappings must retain their definition."""
        if self._path in ("last_received", "update_overdue"):
            return True
        field = fields.get(self._path)
        if field is None:
            return False
        # Class and input changes can be applied to a live binary sensor.
        # Measurement metadata and storage changes need sensor setup again.
        ignored = {FIELD_NAME, "conversion"}
        if self._field.get(FIELD_PLATFORM) == PLATFORM_BINARY_SENSOR:
            ignored.add(FIELD_PRESET)
        return all(
            field.get(key) == self._field.get(key)
            for key in (field.keys() | self._field.keys()) - ignored
        )

    def transfer(self, runtime: HttpDataBridgeRuntime, fields: dict[str, dict[str, Any]]) -> None:
        """Publish the new settings without resetting state or user overrides."""
        self.bind_runtime(runtime)
        if (field := fields.get(self._path)) and field != self._field:
            self._field = field
            self._attr_name = field[FIELD_NAME]
            self.apply_mapping()
            er.async_get(self.hass).async_update_entity(
                self.entity_id, original_name=self._attr_name, original_device_class=self.device_class
            )
        self.async_write_ha_state()

    def apply_mapping(self) -> None:
        """Refresh platform-specific properties after an in-place edit."""

    def bind_runtime(self, runtime: HttpDataBridgeRuntime) -> None:
        """Switch listeners without removing this entity from HA's state machine."""
        if hasattr(self, "_unsubscribe"):
            self._unsubscribe()
        self._runtime = runtime
        self._unsubscribe = runtime.track_entity(self, self._async_handle_runtime_update)

    def _async_handle_runtime_update(self) -> None:
        """Write changed state."""
        self.async_write_ha_state()
