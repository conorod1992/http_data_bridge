"""Contract tests for synthetic sender data."""

import pytest

from custom_components.http_data_bridge.const import (
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
)
from custom_components.http_data_bridge.examples import (
    field_shape,
    mapped_sample_json,
    sender_example,
)
from custom_components.http_data_bridge.helpers import parse_json


@pytest.mark.parametrize(
    ("sample", "path", "expected"),
    [(7, "", 21.5), (True, "", True), ("ready", "", "example"),
     (None, "", None), ({"lesson": {"start": "09:00"}}, "/lesson/start", {"lesson": {"start": "example"}})],
)
def test_synthetic_sender_example(sample, path, expected) -> None:
    """Scalar roots and named JSON paths do not depend on entity labels or real values."""
    field = {FIELD_PATH: path, FIELD_PLATFORM: PLATFORM_SENSOR}
    assert sender_example([field], {path: field_shape(sample, path)}) == {
        "body": expected, "inferred": False, "illustrative": False, "omitted": False,
    }


def test_nested_array_numeric_keys_and_overlapping_group_mappings() -> None:
    """Keep container types and merge mapped children into illustrative groups."""
    sample = {"data": [{"0": {"a/b~": "secret setup value"}, "extra": 4}]}
    paths = ["", "/data", "/data/0/0/a~1b~0"]
    fields = [
        {FIELD_PATH: path, FIELD_PLATFORM: PLATFORM_SENSOR, FIELD_STORE_IN_ATTRIBUTE: True}
        for path in paths
    ]
    assert sender_example(fields, {path: field_shape(sample, path) for path in paths}) == {
        "body": {"data": [{"0": {"a/b~": "example"}}]},
        "inferred": False, "illustrative": True, "omitted": False,
    }


def test_legacy_and_sparse_sender_examples_are_bounded_and_labelled() -> None:
    """Infer object keys conservatively and omit an excessively distant array item."""
    legacy = [
        {FIELD_PATH: "/data/0/state", FIELD_PLATFORM: PLATFORM_BINARY_SENSOR},
        {FIELD_PATH: "/data", FIELD_PLATFORM: PLATFORM_SENSOR, FIELD_STORE_IN_ATTRIBUTE: True},
    ]
    assert sender_example(legacy, {}) == {
        "body": {"data": {"0": {"state": True}}},
        "inferred": True, "illustrative": True, "omitted": False,
    }
    sparse = [{FIELD_PATH: "/items/3"}, {FIELD_PATH: "/items/100000"}]
    assert sender_example(
        sparse, {field[FIELD_PATH]: ["object", "array", "number"] for field in sparse}
    ) == {
        "body": {"items": [None, None, None, 21.5]},
        "inferred": False, "illustrative": False, "omitted": True,
    }


def test_sparse_slots_and_explicit_null_are_distinct() -> None:
    shapes = {
        "/list/10": ["object", "array", "number"],
        "/list/2": ["object", "array", "boolean"],
        "/list/3": ["object", "array", "null"],
        "/list/1/name": ["object", "array", "object", "string"],
        "/list/3/name": ["object", "array", "object", "string"],
    }
    fields = [{FIELD_PATH: path} for path in shapes]
    example = sender_example(fields, shapes)
    assert example == sender_example(list(reversed(fields)), shapes)
    assert example["body"] == {"list": [None, {"name": "example"}, True, *([None] * 7), 21.5]}
    assert example["conflicts"] == ["/list/3/name"]


def test_explicit_whole_message_preserves_sample_and_exact_numbers() -> None:
    sample = parse_json('{"id":9007199254740993,"group":[-0,1.2300000000000000001]}', preserve_numbers=True)
    whole = {FIELD_PATH: "", FIELD_PLATFORM: PLATFORM_SENSOR, FIELD_STORE_IN_ATTRIBUTE: True}
    child = {FIELD_PATH: "/group/1", FIELD_PLATFORM: PLATFORM_SENSOR}
    assert mapped_sample_json(sample, [child, whole]) == '{"id":9007199254740993,"group":[-0,1.2300000000000000001]}'


def test_legacy_children_respect_known_arrays_and_numeric_object_keys():
    """Only canonical indexes can extend an array established by another mapping."""
    fields = [
        {FIELD_PATH: "/rooms/0/0", FIELD_PLATFORM: PLATFORM_BINARY_SENSOR},
        {FIELD_PATH: "/rooms/1/temp", FIELD_UNIT: "°C"},
        {FIELD_PATH: "/rooms", FIELD_STORE_IN_ATTRIBUTE: True},
        {FIELD_PATH: "/rooms/01/temp"},
        {FIELD_PATH: "/rooms/99999999999/temp"},
    ]
    shapes = {"/rooms/1/temp": ["object", "array", "object", "number"]}
    result = sender_example(fields, shapes)
    assert result["body"] == {"rooms": [{"0": True}, {"temp": 21.5}]}
    assert result["inferred"] and result["illustrative"] and result["omitted"]
    assert result["conflicts"] == ["/rooms/01/temp"]


def test_legacy_scalar_and_descendant_cannot_both_match():
    fields = [{FIELD_PATH: "/vehicle"}, {FIELD_PATH: "/vehicle/status"}]
    result = sender_example(fields, {})
    assert result["body"] == {"vehicle": "example"}
    assert result["conflicts"] == ["/vehicle/status"]


def test_private_sample_size_counts_utf8_bytes():
    """Keep Unicode when it fits, but still enforce the wire limit after padding."""
    field = {FIELD_PATH: "/部屋", FIELD_PLATFORM: PLATFORM_SENSOR, FIELD_STORE_IN_ATTRIBUTE: True}
    value = "室" * 50000
    result = mapped_sample_json({"部屋": value, "extra": False}, [field])
    assert result is not None
    assert parse_json(result) == {"部屋": value}
    sparse = {**field, FIELD_PATH: "/2000"}
    assert mapped_sample_json([0] * 2000 + ["室" * 85500], [sparse]) is None


def test_sparse_omission_preserves_known_list_structure():
    fields = [{FIELD_PATH: "/rooms/0/name"}, {FIELD_PATH: "/rooms/50/name"}]
    shapes = {"/rooms/50/name": ["object", "array", "object", "string"]}
    result = sender_example(fields, shapes)
    assert result["omitted"]
    assert result["body"] == {"rooms": [{"name": "example"}]}
