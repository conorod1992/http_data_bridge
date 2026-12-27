"""Generate sender examples from configuration without reading live values."""

from __future__ import annotations

import json
from typing import Any

from .const import (
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    MAX_PAYLOAD_BYTES,
    PLATFORM_BINARY_SENSOR,
)
from .helpers import (
    JsonValue,
    SampleFloat,
    SampleInt,
    get_by_pointer,
    json_kind,
    mapping_value_problem,
    pointer_parts,
)

_MAX_ARRAY_INDEX = 31
_EXAMPLE_BUDGET = 8192
_EMPTY_SLOT = object()
_SYNTHETIC: dict[str, JsonValue] = {
    "number": 21.5,
    "boolean": True,
    "string": "example",
    "null": None,
}


def field_shape(sample: JsonValue, path: str) -> list[str]:
    """Record the JSON kind at each step from root to the selected value."""
    parts = path.split("/")[1:]
    return [
        json_kind(get_by_pointer(sample, "/".join(["", *parts[:depth]])))
        for depth in range(len(parts) + 1)
    ]


def _legacy_kind(field: dict[str, Any], has_children: bool) -> str:
    if field.get(FIELD_PLATFORM) == PLATFORM_BINARY_SENSOR:
        return "boolean"
    if field.get(FIELD_UNIT):
        return "number"
    if field.get(FIELD_STORE_IN_ATTRIBUTE) or has_children:
        return "object"
    return "string"


def _insert(root: list[Any], parts: list[str], kinds: list[str], example: JsonValue = None) -> bool:
    """Merge a compatible path, allowing group and child mappings to overlap."""
    parent = root
    for depth, (key, kind) in enumerate(zip(["0", *parts], kinds, strict=True)):
        if isinstance(parent, list):
            index = int(key)
            parent.extend([_EMPTY_SLOT] * max(0, index + 1 - len(parent)))
            current = parent[index]
        else:
            current = parent.get(key, _EMPTY_SLOT)
        if current is _EMPTY_SLOT:
            current = {} if kind == "object" else [] if kind == "array" else _SYNTHETIC[kind]
            if depth == len(parts) and example is not None:
                current = example
            if isinstance(parent, list):
                parent[index] = current
            else:
                parent[key] = current
        elif json_kind(current) != kind:
            return False
        parent = current
    return True


def _fill_sparse_slots(value: Any) -> JsonValue:
    """Turn unassigned array slots into JSON null after all mappings are added."""
    if isinstance(value, list):
        return [_fill_sparse_slots(child) for child in value]
    if isinstance(value, dict):
        return {key: _fill_sparse_slots(child) for key, child in value.items()}
    return None if value is _EMPTY_SLOT else value


def sender_example(
    fields: list[dict[str, Any]], shapes: dict[str, list[str]]
) -> dict[str, Any]:
    """Produce a bounded editable example and describe its assumptions."""
    root: list[Any] = []
    inferred = illustrative = omitted = False
    conflicts: list[str] = []
    paths = sorted(field[FIELD_PATH] for field in fields)
    next_path = dict(zip(paths, [*paths[1:], ""]))
    remaining = _EXAMPLE_BUDGET
    # Known shapes take precedence. Within each set, build parents first.
    for field in sorted(
        fields, key=lambda field: (field[FIELD_PATH] not in shapes, field[FIELD_PATH])
    ):
        path = field[FIELD_PATH]
        parts = pointer_parts(path)
        kinds = shapes.get(path)
        if not kinds:
            inferred = True
            kinds = [
                *(["object"] * len(parts)),
                _legacy_kind(field, next_path[path].startswith(path + "/")),
            ]
        # A mapping edit can remove a conversion without supplying a
        # new sample. Keep the parent structure but honor the current input type.
        if not field.get("conversion") and kinds[-1] != "null":
            if field.get(FIELD_PLATFORM) == PLATFORM_BINARY_SENSOR:
                kinds = [*kinds[:-1], "boolean"]
            elif field.get(FIELD_UNIT):
                kinds = [*kinds[:-1], "number"]
        illustrative |= kinds[-1] in ("object", "array")
        # Bound both an individual gap and the total size, including pretty-print
        # indentation for deep paths and the nulls used as array placeholders.
        cost = len(path) * 6 + (len(parts) + 1) ** 2
        for key, kind in zip(parts, kinds):
            if kind == "array":
                if len(key) > 2 or not key.isascii() or not key.isdecimal() or int(key) > _MAX_ARRAY_INDEX:
                    cost = remaining + 1
                    break
                cost += int(key) * (8 + 2 * len(parts))
        if cost > remaining:
            omitted = True
            continue
        remaining -= cost
        example = {
            "number": "21.4", "on_off": "ON", "true_false": "true", "zero_one": 1,
        }.get(field.get("conversion"))
        if field.get("preset") == "timestamp":
            example = "2026-01-01T12:00:00Z"
        if not _insert(root, parts, kinds, example):
            conflicts.append(path)

    return {
        "body": _fill_sparse_slots(root[0]) if root else {},
        "inferred": inferred,
        "illustrative": illustrative,
        "omitted": omitted,
        **({"conflicts": conflicts} if conflicts else {}),
    }


def _project_sample(sample: JsonValue, selection: dict[str, Any] | None) -> JsonValue:
    if selection is None:
        return sample
    if isinstance(sample, list):
        selected: list[JsonValue] = [None] * (max(map(int, selection)) + 1)
        for key, children in selection.items():
            index = int(key)
            selected[index] = _project_sample(sample[index], children)
        return selected
    assert isinstance(sample, dict)
    return {
        key: _project_sample(sample[key], children)
        for key, children in selection.items()
    }


def _sample_json(value: JsonValue) -> str:
    """Encode a projected sample without converting its number literals."""
    if isinstance(value, (SampleInt, SampleFloat)):
        return value.literal
    if isinstance(value, list):
        return "[" + ",".join(_sample_json(child) for child in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(
            f"{json.dumps(key)}:{_sample_json(child)}" for key, child in value.items()
        ) + "}"
    return json.dumps(value)


def mapped_sample_json(sample: JsonValue, fields: list[dict[str, Any]]) -> str | None:
    """Return exact JSON text for the selected paths in a temporary setup sample."""
    selection: dict[str, Any] | None = {}
    for field in sorted(fields, key=lambda field: field[FIELD_PATH]):
        path = field[FIELD_PATH]
        try:
            value = get_by_pointer(sample, path)
        except KeyError:
            continue
        if mapping_value_problem(field, value):
            continue
        if not path:
            selection = None
            break
        *parents, key = pointer_parts(path)
        branch = selection
        for parent in parents:
            branch = branch.setdefault(parent, {})
            if branch is None:
                break
        if branch is not None:
            branch[key] = None

    if selection == {}:
        return None
    result = _sample_json(_project_sample(sample, selection))
    # Array padding and escaped strings can make a projection larger than the
    # original request. Fall back to the synthetic example if it cannot be sent.
    return result if len(result) <= MAX_PAYLOAD_BYTES else None
