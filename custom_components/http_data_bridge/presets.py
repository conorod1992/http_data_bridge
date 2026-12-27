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


BINARY_CLASSES = ("connectivity", "motion", "occupancy", "door", "window", "moisture", "battery", "problem")
CONVERSIONS = {
    "number": "Numeric text",
    "on_off": "ON / OFF",
    "true_false": "Text true / false",
    "zero_one": "Integer 1 / 0",
}


def apply_conversion(field: dict[str, Any], mode: str) -> None:
    """Reject incompatible options even when supplied by a custom client."""
    if not mode:
        return
    binary = field.get(FIELD_PLATFORM) == "binary_sensor"
    if (mode not in CONVERSIONS or (mode == "number") == binary
            or field.get(FIELD_STORE_IN_ATTRIBUTE) or field.get(FIELD_PRESET) == "timestamp"):
        raise ValueError("Choose a conversion compatible with this entity")
    field["conversion"] = mode


def measurement(label: str, units: tuple[str, ...], device: SensorDeviceClass) -> MeasurementPreset:
    return MeasurementPreset(label, units, device, SensorStateClass.MEASUREMENT)


PRESETS = {
    "humidity": measurement("Humidity", ("%",), SensorDeviceClass.HUMIDITY),
    "battery": measurement("Battery", ("%",), SensorDeviceClass.BATTERY),
    "voltage": measurement("Voltage", ("V", "mV"), SensorDeviceClass.VOLTAGE),
    "current": measurement("Current", ("A", "mA"), SensorDeviceClass.CURRENT),
    "frequency": measurement("Frequency", ("Hz",), SensorDeviceClass.FREQUENCY),
    "pressure": measurement("Pressure", ("hPa", "bar", "Pa"), SensorDeviceClass.PRESSURE),
    "illuminance": measurement("Illuminance", ("lx",), SensorDeviceClass.ILLUMINANCE),
    "co2": measurement("Carbon dioxide", ("ppm",), SensorDeviceClass.CO2),
    "pm25": measurement("PM2.5", ("µg/m³",), SensorDeviceClass.PM25),
    "duration": measurement("Duration", ("s", "min", "h"), SensorDeviceClass.DURATION),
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
    if field[FIELD_PLATFORM] == "binary_sensor" and key in BINARY_CLASSES:
        field[FIELD_PRESET] = key
        return
    if (key == "timestamp" and field[FIELD_PLATFORM] == PLATFORM_SENSOR
            and not field.get(FIELD_UNIT) and not field.get(FIELD_STORE_IN_ATTRIBUTE)):
        field[FIELD_PRESET] = key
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
