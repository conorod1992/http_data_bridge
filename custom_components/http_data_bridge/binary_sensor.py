"""Binary sensor platform for HTTP Data Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_FIELDS, FIELD_PLATFORM, PLATFORM_BINARY_SENSOR
from .data import HttpDataBridgeManager, HttpDataBridgeRuntime
from .entity import HttpDataBridgeEntity
from .helpers import converted_value, mapping_value_is_available


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors for every configured push-source subentry."""
    manager: HttpDataBridgeManager = entry.runtime_data

    manager.register_platform(async_add_entities, _entities)


def _entities(runtime: HttpDataBridgeRuntime) -> list[BinarySensorEntity]:
    """Build binary sensors for one source."""
    entities: list[BinarySensorEntity] = [
        HttpDataBridgeBinarySensor(runtime, field)
        for field in runtime.config.get(CONF_FIELDS, [])
        if field.get(FIELD_PLATFORM) == PLATFORM_BINARY_SENSOR
    ]
    entities.append(UpdateOverdue(runtime))
    return entities


class UpdateOverdue(HttpDataBridgeEntity, BinarySensorEntity):
    """Report source silence independently of retained field availability."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, runtime: HttpDataBridgeRuntime) -> None:
        # A non-pointer cannot collide with a mapped path.
        super().__init__(runtime, {"name": "Update overdue", "path": "update_overdue"})

    @property
    def available(self) -> bool:
        return self._runtime.enabled and self._runtime.stale_after > 0

    @property
    def is_on(self) -> bool | None:
        return self._runtime.overdue


class HttpDataBridgeBinarySensor(HttpDataBridgeEntity, BinarySensorEntity):
    """Represent one selected JSON boolean as a binary sensor."""

    def __init__(
        self,
        runtime: HttpDataBridgeRuntime,
        field: dict[str, Any],
    ) -> None:
        """Initialize binary sensor."""
        super().__init__(runtime, field)
        self.apply_mapping()

    def apply_mapping(self) -> None:
        """Apply or clear the provider class without overriding a user's choice."""
        preset = self._field.get("preset")
        self._attr_device_class = BinarySensorDeviceClass(preset) if preset else None

    @property
    def available(self) -> bool:
        """Return whether a fresh boolean value is present."""
        if not super().available:
            return False
        try:
            return mapping_value_is_available(self._field, self._value())
        except KeyError:
            return False

    @property
    def is_on(self) -> bool | None:
        """Return latest boolean value."""
        try:
            value = converted_value(self._field, self._value())
        except KeyError:
            return None
        return value if isinstance(value, bool) else None
