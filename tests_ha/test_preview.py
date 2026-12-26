"""Verify the admin panel displays HA state and performs read-only previews."""

from __future__ import annotations

import json
from unittest.mock import patch

from homeassistant.helpers import entity_registry as er

from custom_components.http_data_bridge.const import DOMAIN

URL = "/api/webhook/test-http-data-bridge-webhook"


async def _call(ws, action, **data):
    await ws.send_json_auto_id({"type": f"{DOMAIN}/{action}", **data})
    return await ws.receive_json()


async def _source(ws):
    return (await _call(ws, "sources"))["result"]["sources"][0]


async def test_exact_live_numbers_and_disabled_entities(
    hass, entry_factory, hass_client, hass_ws_client
):
    """Match the entity registry and cross the JS integer boundary losslessly."""
    entry = entry_factory(
        local_only=True,
        fields=[
            {"path": "/id", "name": "ID", "platform": "sensor"},
            {"path": "/meta", "name": "Meta", "platform": "sensor", "store_in_attribute": True},
        ],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    ws = await hass_ws_client(hass)
    for number in [2**53 - 1, 2**53 + 1, -(2**53 + 1)]:
        meta = {"numbers": [{"id": number}]}
        assert (await client.post(URL, json={"id": number, "meta": meta})).status == 200
        source = await _source(ws)
        field, details = source["fields"]
        assert hass.states.get(field["entity_id"]).state == str(number)
        result = (await _call(ws, "attribute_value", source_id="test-source-id", path="/meta"))[
            "result"
        ]
        if abs(number) > 2**53 - 1:
            assert field["value"] == str(number)
            assert json.loads(result["value_json"]) == meta and "value" not in result
        else:
            assert field["value"] == number and result["value"] == meta
    registry = er.async_get(hass)
    registry.async_update_entity(details["entity_id"], disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert (await client.post(URL, json={"id": 0, "meta": {"private": True}})).status == 200
    source = await _source(ws)
    assert source["last_request"]["applied"] == 2
    assert source["fields"][1]["disabled"] and not source["fields"][1]["available"]
    assert source["fields"][0]["available"] and not source["fields"][0]["disabled"]
    assert (await _call(ws, "attribute_value", source_id="test-source-id", path="/meta"))[
        "result"
    ] == {
        "available": False,
        "value": None,
    }


async def test_preview_predicts_real_mapping_results_without_writes(
    hass, entry_factory, hass_client, hass_ws_client
):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_client()
    ws = await hass_ws_client(hass)
    assert (await client.post(URL, json={"temperature": 19, "online": True})).status == 200
    runtime = entry.runtime_data.sources["test-source-subentry"]
    before = await _source(ws)
    stored = runtime._storage_payload()
    states = [hass.states.get(field["entity_id"]) for field in before["fields"]]
    pending = runtime._checkpoint_scheduled

    async def preview(raw, revision=before["revision"]):
        return await _call(
            ws, "source/preview", source_id="test-source-id", revision=revision, sample_payload=raw
        )

    with (
        patch.object(runtime._store, "async_save") as save,
        patch.object(runtime._store, "async_delay_save") as delay,
        patch.object(runtime, "_notify_listeners") as notify,
    ):
        result = await preview('{"temperature":23,"secret":"omit me"}')
        assert result["result"] == {
            "outcomes": [
                {"action": "update", "reason": None},
                {"action": "unavailable", "reason": "missing"},
            ]
        }
        incompatible = await preview('{"temperature":"warm","online":1}')
        assert incompatible["result"]["outcomes"] == [
            {"action": "unavailable", "reason": "expected_number"},
            {"action": "unavailable", "reason": "expected_boolean"},
        ]
        for raw, code in [
            ("{}", "source_changed"),
            ("{", "invalid_json"),
            ("1" * 50, "integer_out_of_range"),
            (" " * (256 * 1024 + 1), "payload_too_large"),
        ]:
            response = await preview(raw, "old" if raw == "{}" else before["revision"])
            assert response["error"]["code"] == code
        assert before == await _source(ws)
        assert [hass.states.get(field["entity_id"]) for field in before["fields"]] == states
        assert runtime._storage_payload() == stored
        assert pending == runtime._checkpoint_scheduled
        save.assert_not_called()
        delay.assert_not_called()
        notify.assert_not_called()
    assert (await client.post(URL, json={"temperature": "warm", "online": 1})).status == 200
    assert runtime.last_request["unmatched"] == {
        str(index): result["reason"]
        for index, result in enumerate(incompatible["result"]["outcomes"])
    }


async def test_preview_identifies_a_disabled_source(hass, entry_factory, hass_ws_client):
    entry = entry_factory(local_only=True, enabled=False)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    source = await _source(ws)
    preview = await _call(
        ws,
        "source/preview",
        source_id=source["source_id"],
        revision=source["revision"],
        sample_payload='{"temperature": 42}',
    )
    assert {row["action"] for row in preview["result"]["outcomes"]} == {"source_disabled"}
