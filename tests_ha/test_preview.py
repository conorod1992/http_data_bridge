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
    assert source["fields"][1]["can_enable"]
    assert not source["fields"][0]["can_enable"]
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


async def test_preview_normalizes_values_and_keeps_stale_distinct(
    hass, entry_factory, hass_ws_client
):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    entry = entry_factory(
        local_only=True,
        stale_after=60,
        extra_source_data={"partial": True},
        fields=[
            {"path": "/temp", "name": "Temp", "platform": "sensor", "conversion": "number"},
            {"path": "/door", "name": "Door", "platform": "binary_sensor", "conversion": "on_off"},
            {"path": "/time", "name": "Event", "platform": "sensor", "preset": "timestamp"},
            {"path": "/json", "name": "JSON", "platform": "sensor", "store_in_attribute": True},
        ],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources["test-source-subentry"]
    await runtime.async_accept_payload(
        {"temp": "19", "door": "ON", "time": "2026-01-02T03:04:05Z", "json": [False]}
    )
    ws = await hass_ws_client(hass)
    source = await _source(ws)
    before = runtime._storage_payload()

    async def preview(payload):
        response = await _call(
            ws,
            "source/preview",
            source_id=source["source_id"],
            revision=source["revision"],
            sample_payload=json.dumps(payload),
        )
        return [r["action"] for r in response["result"]["outcomes"]]

    assert await preview(
        {"temp": 19, "door": True, "time": "2026-01-02T04:04:05+01:00", "json": [0]}
    ) == ["unchanged", "unchanged", "unchanged", "update"]
    assert await preview({"temp": None}) == ["unknown", "retain", "retain", "retain"]
    with patch.object(
        dt_util, "utcnow", return_value=runtime.last_received + timedelta(seconds=61)
    ):
        assert await preview({"temp": 19}) == ["update"] + ["retain_unavailable"] * 3
    assert runtime._storage_payload() == before
    await runtime.async_accept_payload({"typo": 20})
    result = (await _source(ws))["last_request"]
    assert result["result"] == "no_matches" and result["retained"] == 4


async def test_preview_compares_published_scalar_state(hass, entry_factory, hass_ws_client):
    entry = entry_factory(
        local_only=True,
        fields=[
            {"path": "/value", "name": "Status", "platform": "sensor"},
            {"path": "/code", "name": "Code", "platform": "sensor"},
        ],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources["test-source-subentry"]
    await runtime.async_accept_payload({"value": True, "code": 42})
    ws = await hass_ws_client(hass)
    source = await _source(ws)
    preview = await _call(
        ws,
        "source/preview",
        source_id=source["source_id"],
        revision=source["revision"],
        sample_payload='{"value":"on","code":"42"}',
    )
    assert [row["action"] for row in preview["result"]["outcomes"]] == ["unchanged", "unchanged"]
    assert runtime.values == {"/value": True, "/code": 42}


async def test_timestamp_preview_matches_ha_precision(hass, entry_factory, hass_ws_client):
    entry = entry_factory(
        local_only=True,
        fields=[{"path": "/t", "name": "Event", "platform": "sensor", "preset": "timestamp"}],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources["test-source-subentry"]
    ws = await hass_ws_client(hass)
    source = await _source(ws)
    entity = source["fields"][0]["entity_id"]
    await runtime.async_accept_payload({"t": "2026-03-01T10:00:00.123Z"})
    for value, action in (
        ("2026-03-01T11:00:00.678+01:00", "unchanged"),
        ("2026-03-01T10:00:01.000Z", "update"),
    ):
        before = hass.states.get(entity).state
        reply = await _call(
            ws,
            "source/preview",
            source_id=source["source_id"],
            revision=source["revision"],
            sample_payload=json.dumps({"t": value}),
        )
        assert reply["result"]["outcomes"][0]["action"] == action
        await runtime.async_accept_payload({"t": value})
        assert (hass.states.get(entity).state == before) == (action == "unchanged")
        assert runtime.values["/t"] == value


async def test_reserved_text_warnings(hass, entry_factory, hass_ws_client, hass_client):
    entry = entry_factory(
        local_only=True,
        fields=[
            {"path": "/status", "name": "Status", "platform": "sensor"},
            {"path": "/raw", "name": "Raw", "platform": "sensor", "store_in_attribute": True},
        ],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    client = await hass_client()
    source = await _source(ws)
    for value in ("unknown", "unavailable"):
        payload = {"status": value, "raw": value}
        reason = "reserved_" + value
        preview = await _call(
            ws,
            "source/preview",
            source_id=source["source_id"],
            revision=source["revision"],
            sample_payload=json.dumps(payload),
        )
        assert preview["result"]["outcomes"] == [
            {"action": value, "reason": reason},
            {"action": "update", "reason": None},
        ]
        response = await (await client.post(URL, json=payload)).json()
        assert response["matched"] == 2 and response["warnings"] == {"0": reason}
        assert (await _source(ws))["last_request"]["warnings"] == {"0": reason}
        assert hass.states.get(source["fields"][0]["entity_id"]).state == value
        assert hass.states.get(source["fields"][1]["entity_id"]).attributes["value"] == value
    for value in (None, "Unknown", "OK"):
        response = await (await client.post(URL, json={"status": value, "raw": value})).json()
        assert "warnings" not in response
        assert "warnings" not in (await _source(ws))["last_request"]


async def test_partial_preview_retains_unavailable_state(hass, entry_factory, hass_ws_client):
    entry = entry_factory(
        local_only=True,
        extra_source_data={"partial": True},
        fields=[{"path": "/status", "name": "Status", "platform": "sensor"}],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources["test-source-subentry"]
    ws = await hass_ws_client(hass)
    await runtime.async_accept_payload({"status": "unavailable"})
    source = await _source(ws)
    assert not source["fields"][0]["available"]
    preview = await _call(
        ws,
        "source/preview",
        source_id=source["source_id"],
        revision=source["revision"],
        sample_payload="{}",
    )
    assert preview["result"]["outcomes"][0]["action"] == "retain_unavailable"
    await runtime.async_accept_payload({})
    assert not (await _source(ws))["fields"][0]["available"]
    assert runtime.last_request["retained"] == 1
