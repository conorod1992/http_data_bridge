"""Generate sender examples from configuration without reading live values."""

from __future__ import annotations

from typing import Any

from .const import (
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PLATFORM_BINARY_SENSOR,
)
from .helpers import JsonValue, get_by_pointer, json_kind, pointer_parts

_MAX_ARRAY_INDEX = 31
_EXAMPLE_BUDGET = 8192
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


def _insert(root: list[JsonValue], parts: list[str], kinds: list[str]) -> bool:
    """Merge a compatible path, allowing group and child mappings to overlap."""
    parent: list[JsonValue] | dict[str, JsonValue] = root
    for key, kind in zip(["0", *parts], kinds, strict=True):
        if isinstance(parent, list):
            index = int(key)
            parent.extend([None] * max(0, index + 1 - len(parent)))
            current = parent[index]
        else:
            current = parent.get(key)
        if current is None:
            current = {} if kind == "object" else [] if kind == "array" else _SYNTHETIC[kind]
            if isinstance(parent, list):
                parent[index] = current
            else:
                parent[key] = current
        elif json_kind(current) != kind:
            return False
        parent = current
    return True


def sender_example(
    fields: list[dict[str, Any]], shapes: dict[str, list[str]]
) -> dict[str, Any]:
    """Produce a bounded editable example and describe its assumptions."""
    root: list[JsonValue] = []
    inferred = illustrative = omitted = False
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
        if cost > remaining or not _insert(root, parts, kinds):
            omitted = True
            continue
        remaining -= cost

    return {
        "body": root[0] if root else {},
        "inferred": inferred,
        "illustrative": illustrative,
        "omitted": omitted,
    }
