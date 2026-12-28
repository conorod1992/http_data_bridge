"""Payload helpers for HTTP Data Bridge."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from hashlib import sha256
import json
import math
import re
from typing import Any
from uuid import uuid4

from homeassistant.const import MAX_LENGTH_STATE_STATE

from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_FIELD_VERSIONS,
    CONF_FIELDS,
    CONF_LEGACY_INVALIDATED,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_PRESET,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
)

JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]

_CANONICAL_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]*")
_MAX_JSON_DEPTH = 128


def validate_stale_after(value: Any) -> int:
    """Keep the timeout exact across native selectors, storage and JavaScript."""
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError("Stale timeout must be a whole number of seconds")
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError) as err:
        raise ValueError("Stale timeout must be a whole number of seconds") from err
    if not 0 <= seconds < 2**53:
        raise ValueError("Enter a non-negative timeout within the supported range")
    return seconds


def update_field_versions(
    previous: Mapping[str, Any], data: dict[str, Any]
) -> None:
    """Identify readings that belong to the current mapping even across offline edits."""
    units = {f[FIELD_PATH]: f.get(FIELD_UNIT) for f in previous.get(CONF_FIELDS, [])}
    versions = previous.get(CONF_FIELD_VERSIONS, {})
    current = {}
    for field in data[CONF_FIELDS]:
        path = field[FIELD_PATH]
        if path not in units or units[path] != field.get(FIELD_UNIT):
            # Comparing units alone cannot detect A -> B -> A or delete/re-add.
            current[path] = uuid4().hex
        elif path in versions:
            current[path] = versions[path]
    # Preserve pre-version invalidations until their mappings are removed.
    legacy = set(previous.get(CONF_LEGACY_INVALIDATED, ()))
    data.pop(CONF_LEGACY_INVALIDATED, None)
    if legacy:
        retained = [f[FIELD_PATH] for f in data[CONF_FIELDS] if f[FIELD_PATH] in legacy]
        if retained:
            data[CONF_LEGACY_INVALIDATED] = retained
    if current:
        data[CONF_FIELD_VERSIONS] = current
    else:
        data.pop(CONF_FIELD_VERSIONS, None)


def source_revision(title: str, data: Mapping[str, Any]) -> str:
    """Fingerprint source configuration independently of runtime and Cloud status."""
    settings = {key: value for key, value in data.items() if key != CONF_CLOUDHOOK_URL}
    encoded = json.dumps([title, settings], sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode()).hexdigest()


class IntegerOutOfRange(ValueError):
    """An integer would be rejected by Home Assistant's JSON serializer."""


def _parse_integer(literal: str, *, preserve: bool) -> int:
    """Bound even very long literals before converting them to Python integers."""
    if len(literal) > 20 or not -(2**63) <= (value := int(literal)) < 2**64:
        raise IntegerOutOfRange("Quote large identifiers as JSON strings")
    return SampleInt(literal) if preserve else value


class SampleInt(int):
    """A setup-only integer with its original JSON spelling."""

    def __new__(cls, literal: str):
        value = super().__new__(cls, literal)
        value.literal = literal
        return value


class SampleFloat(float):
    """A setup-only finite float with its original JSON spelling."""

    def __new__(cls, literal: str):
        value = super().__new__(cls, _parse_finite_float(literal))
        value.literal = literal
        return value


def _reject_json_constant(value: str) -> None:
    """Reject non-standard JSON constants such as NaN and Infinity."""
    raise ValueError(value)


def _parse_finite_float(value: str) -> float:
    """Parse a JSON float without allowing Python overflow to infinity."""
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(value)
    return parsed


def _validate_json_depth(value: JsonValue) -> None:
    """Reject pathologically deep JSON without recursive Python traversal."""
    stack: list[tuple[JsonValue, int]] = [(value, 0)]

    while stack:
        current, depth = stack.pop()
        if depth > _MAX_JSON_DEPTH:
            raise ValueError("JSON nesting is too deep")

        if isinstance(current, dict):
            for key in current:
                # Escaped lone surrogates parse in Python but cannot be sent to HA.
                key.encode("utf-8")
            stack.extend((child, depth + 1) for child in current.values())
        elif isinstance(current, list):
            stack.extend((child, depth + 1) for child in current)
        elif isinstance(current, str):
            current.encode("utf-8")


def parse_json(raw: str, *, preserve_numbers: bool = False) -> JsonValue:
    """Parse strict JSON into the scalar/container types supported by the bridge."""
    parsed: JsonValue = json.loads(
        raw,
        parse_constant=_reject_json_constant,
        parse_int=lambda literal: _parse_integer(literal, preserve=preserve_numbers),
        parse_float=SampleFloat if preserve_numbers else _parse_finite_float,
    )
    _validate_json_depth(parsed)
    return parsed


def _escape_pointer_part(part: str) -> str:
    """Escape one JSON Pointer segment."""
    return part.replace("~", "~0").replace("/", "~1")


def _unescape_pointer_part(part: str) -> str:
    """Unescape one JSON Pointer segment."""
    return part.replace("~1", "/").replace("~0", "~")


def pointer_parts(pointer: str) -> list[str]:
    """Return decoded segments of a JSON Pointer."""
    return [_unescape_pointer_part(part) for part in pointer.split("/")[1:]]


def json_kind(value: JsonValue) -> str:
    """Name the type of a JSON value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    return "number"


def iter_json_nodes(value: JsonValue, pointer: str = "") -> Iterator[tuple[str, JsonValue]]:
    """Yield every JSON node, including root and containers, without recursion."""
    stack: list[tuple[str, JsonValue]] = [(pointer, value)]

    while stack:
        current_pointer, current = stack.pop()
        yield current_pointer, current

        if isinstance(current, dict):
            # Reverse before pushing so iteration order remains the same as the
            # original JSON object when values are popped from the stack.
            for key, child in reversed(list(current.items())):
                child_pointer = (
                    f"{current_pointer}/{_escape_pointer_part(str(key))}"
                )
                stack.append((child_pointer, child))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                child_pointer = f"{current_pointer}/{index}"
                stack.append((child_pointer, current[index]))


def iter_scalar_fields(value: JsonValue, pointer: str = "") -> Iterator[tuple[str, JsonValue]]:
    """Yield JSON Pointer paths for scalar leaf values without recursive traversal."""
    for current_pointer, current in iter_json_nodes(value, pointer):
        if not isinstance(current, (dict, list)):
            yield current_pointer, current


def get_by_pointer(value: JsonValue, pointer: str) -> JsonValue:
    """Read a value using RFC 6901-style JSON Pointer syntax."""
    if pointer == "":
        return value
    if not pointer.startswith("/"):
        raise KeyError(pointer)

    current: Any = value
    for part in pointer_parts(pointer):
        if isinstance(current, dict):
            current = current[part]
            continue
        if isinstance(current, list):
            # Array references generated by this integration are canonical,
            # non-negative decimal indexes. Reject Python-style negative indexes
            # and leading-zero aliases so an upstream object-to-array shape change
            # cannot silently redirect an existing mapping to a different element.
            if (
                len(part) > len(str(len(current)))
                or _CANONICAL_ARRAY_INDEX.fullmatch(part) is None
            ):
                raise KeyError(pointer)
            try:
                current = current[int(part)]
            except IndexError as err:
                raise KeyError(pointer) from err
            continue
        raise KeyError(pointer)

    return current


def pointer_to_label(pointer: str) -> str:
    """Convert a JSON Pointer into a readable dotted/indexed path."""
    if pointer == "":
        return "$"

    parts = pointer_parts(pointer)
    label = ""
    for part in parts:
        if part.isdigit():
            label += f"[{part}]"
        elif not part or any(character in part for character in ".[]"):
            label += f"[{json.dumps(part, ensure_ascii=False)}]"
        else:
            label = f"{label}.{part}" if label else part
    return label


def suggested_name(pointer: str) -> str:
    """Create a human-friendly default name from a pointer."""
    if not pointer:
        return "Payload"
    leaf = _unescape_pointer_part(pointer.rsplit("/", 1)[-1])
    return leaf.replace("_", " ").replace("-", " ").strip().title() or "Value"


def suggested_names(fields: Mapping[str, JsonValue]) -> dict[str, str]:
    """Disambiguate repeated leaves with the nearest useful parent or array item."""
    def label(path: str) -> str:
        parent, _, part = path.rpartition("/")
        if path and isinstance(fields.get(parent), list):
            return f"Item {int(part) + 1}"
        if not path and not isinstance(fields.get(""), (dict, list)):
            return "Value"
        return suggested_name(path)

    names = {path: label(path) for path in fields}
    parents = {path: path.rpartition("/")[0] for path in names}
    while True:
        counts = Counter(names.values())
        pending = [path for path, name in names.items() if counts[name] > 1 and parents[path]]
        if not pending:
            return names
        for path in pending:
            parent = parents[path]
            names[path] = f"{label(parent)} {names[path]}"
            parents[path] = parent.rpartition("/")[0]


def sample_display(value: JsonValue, *, limit: int = 80) -> str:
    """Return a compact representation suitable for selector labels."""
    if value is None:
        text = "null"
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, dict):
        count = len(value)
        text = f"object ({count} key{'s' if count != 1 else ''})"
    elif isinstance(value, list):
        count = len(value)
        text = f"array ({count} item{'s' if count != 1 else ''})"
    else:
        text = str(value)

    if len(text) > limit:
        return f"{text[: limit - 1]}…"
    return text


def normalise_sensor_value(value: JsonValue) -> str | int | float | None:
    """Normalise a JSON scalar for a SensorEntity."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (str, int, float)):
        return value
    return None


def same_json(left: JsonValue, right: JsonValue) -> bool:
    """Compare JSON trees without equating booleans to numbers."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(same_json(a, b) for a, b in zip(left, right, strict=True))
    return left == right


def converted_value(field: dict[str, Any], value: JsonValue) -> JsonValue:
    """Convert only explicitly selected formats. Keep raw values in storage."""
    mode = field.get("conversion")
    if mode == "number" and isinstance(value, str):
        try:
            number = parse_json(value)
        except (ValueError, RecursionError):
            return value
        if type(number) in (float, int):
            return number
    if mode == "zero_one" and isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    if mode in ("on_off", "true_false") and isinstance(value, str):
        yes, no = mode.split("_")
        if value.casefold() in (yes, no):
            return value.casefold() == yes
    return value


def timestamp_value(value: JsonValue) -> datetime | None:
    """Require a timezone so that the local date cannot silently shift."""
    if isinstance(value, str) and "T" in value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo:
                return parsed.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def reserved_state_warning(field: dict[str, Any], value: JsonValue) -> str | None:
    """Warn without rejecting literal text accepted by existing scalar mappings."""
    if (
        field.get(FIELD_PLATFORM) == PLATFORM_SENSOR
        and not field.get(FIELD_STORE_IN_ATTRIBUTE)
        and isinstance(value, str)
        and value in ("unknown", "unavailable")
    ):
        return f"reserved_{value}"
    return None


def mapping_value_problem(field: dict[str, Any], value: JsonValue) -> str | None:
    """Return a fixed diagnostic code when the entity cannot represent a value."""
    platform = str(field.get(FIELD_PLATFORM, ""))

    if value is None:
        return None
    value = converted_value(field, value)
    if field.get("preset") == "timestamp":
        return None if timestamp_value(value) else "expected_timestamp"
    if field.get("conversion") == "number" and (not isinstance(value, (int, float)) or isinstance(value, bool)):
        return "expected_number"
    if platform == PLATFORM_BINARY_SENSOR:
        return None if isinstance(value, bool) else "expected_boolean"

    if platform != PLATFORM_SENSOR:
        return "unsupported_entity"

    if bool(field.get(FIELD_STORE_IN_ATTRIBUTE, False)):
        return None

    if isinstance(value, (dict, list)):
        return "structured_value"

    if field.get(FIELD_UNIT) and not (
        isinstance(value, (int, float)) and not isinstance(value, bool)
    ):
        return "expected_number"
    if field.get(FIELD_PRESET) == "energy_increasing" and isinstance(value, (int, float)) and value < 0:
        return "negative_counter"

    normalised = normalise_sensor_value(value)
    if normalised is not None and len(str(normalised)) > MAX_LENGTH_STATE_STATE:
        return "value_too_long"
    return None


def mapping_value_is_available(field: dict[str, Any], value: JsonValue) -> bool:
    """Return whether a mapped JSON value can be represented by its HA entity."""
    return mapping_value_problem(field, value) is None
