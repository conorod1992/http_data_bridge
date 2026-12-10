"""Contract tests for synthetic sender data."""

import pytest

from custom_components.http_data_bridge.const import (
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
)
from custom_components.http_data_bridge.examples import field_shape, sender_example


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
