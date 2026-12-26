"""Opt-in measurement metadata shared by the two setup experiences."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfEnergy, UnitOfPower, UnitOfTemperature

from .const import (
    FIELD_PLATFORM,
    FIELD_PRESET,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PLATFORM_SENSOR,
)


@dataclass(frozen=True)
class MeasurementPreset:
    """One explicit, compatible combination of HA statistics metadata."""

    label: str
    units: tuple[str, ...]
    device_class: SensorDeviceClass
    state_class: SensorStateClass


PRESETS = {
    "temperature": MeasurementPreset(
        "Temperature",
        (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT),
        SensorDeviceClass.TEMPERATURE,
        SensorStateClass.MEASUREMENT,
    ),
    "power": MeasurementPreset(
        "Power",
        (UnitOfPower.WATT, UnitOfPower.KILO_WATT),
        SensorDeviceClass.POWER,
        SensorStateClass.MEASUREMENT,
    ),
    "energy_increasing": MeasurementPreset(
        "Energy counter that increases and may reset to zero",
        (UnitOfEnergy.KILO_WATT_HOUR,),
        SensorDeviceClass.ENERGY,
        SensorStateClass.TOTAL_INCREASING,
    ),
}


def apply_preset(field: dict[str, Any], key: str) -> None:
    """Reject inferred or incompatible statistics on binary or attribute data."""
    if not key:
        return
    preset = PRESETS.get(key)
    if (
        preset is None
        or field[FIELD_PLATFORM] != PLATFORM_SENSOR
        or field.get(FIELD_STORE_IN_ATTRIBUTE)
        or field.get(FIELD_UNIT) not in preset.units
    ):
        raise ValueError("Choose a compatible unit and numeric sensor for the measurement preset")
    field[FIELD_PRESET] = key
