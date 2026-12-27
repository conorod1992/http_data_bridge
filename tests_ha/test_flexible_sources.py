"""Cross-check source options against actual HA state, local HTTP, storage and preview."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.http_data_bridge.const import DOMAIN
from custom_components.http_data_bridge.helpers import converted_value, mapping_value_problem
from custom_components.http_data_bridge.presets import PRESETS, apply_preset

SUB = "test-source-subentry"
URL = "/api/webhook/test-http-data-bridge-webhook"


async def _call(ws, action, **data):
    await ws.send_json_auto_id({"type": f"{DOMAIN}/{action}", **data})
    return await ws.receive_json()


async def _first(ws):
    return (await _call(ws, "sources"))["result"]["sources"][0]


async def test_pre_upgrade_snapshot_uses_original_time(hass, entry_factory, hass_storage):
    entry = entry_factory(local_only=True, stale_after=120, extra_source_data={"partial": True})
    previous = dt_util.utcnow() - timedelta(seconds=90)
    hass_storage["http_data_bridge.test-source-id"] = {
        "version": 1, "key": "http_data_bridge.test-source-id",
        "data": {"values": {"/online": True}, "last_received": previous.isoformat()},
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = entry.runtime_data.sources[SUB]
    await runtime.async_accept_payload({"temperature": 42})
    assert runtime.field_times["/online"] == previous
    assert runtime.field_fresh("/online")
    with patch.object(dt_util, "utcnow", return_value=previous + timedelta(seconds=121)):
        assert not runtime.field_fresh("/online")
        assert runtime.field_fresh("/temperature")


async def test_rotation_and_conversions(hass, entry_factory, hass_client, hass_ws_client):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    ws = await hass_ws_client(hass)
    original = await _first(ws)
    runtime = entry.runtime_data.sources[SUB]
    await runtime.async_accept_payload({"temperature": 18, "online": True})
    settings = {
        "source_id": original["source_id"],
        "revision": original["revision"],
        "name": original["name"],
        "rotate": True,
        "partial": True,
        "changes_only": True,
        "local_only": True,
        "enabled": True,
        "stale_after": 120,
        "replace_mappings": False,
    }
    reply = await _call(ws, "source/save", **settings)
    assert reply["success"], reply
    await hass.async_block_till_done()
    rotated = await _first(ws)
    assert rotated["webhook_url"] != original["webhook_url"]
    assert rotated["source_id"] == original["source_id"]
    assert rotated["fields"][0]["entity_id"] == original["fields"][0]["entity_id"]
    assert rotated["fields"][0]["value"] == 18
    assert rotated["changes_only"] and rotated["partial"]
    assert (await _call(ws, "source/save", **settings))["error"]["code"] == "source_changed"
    assert not await runtime.async_accept_payload({"temperature": 99})
    assert not await (await client.post(URL, json={"temperature": 88})).read()
    new = entry.runtime_data.sources[SUB]
    assert new.values["/temperature"] == 18
    url = "/api/webhook/" + new.webhook_id
    resp = await client.post(url, json={"temperature": 19})
    assert await resp.json() == {
        "ok": True,
        "matched": 1,
        "retained": 1,
        "total": 2,
        "result": "partial",
    }
    preview = await _call(
        ws,
        "source/preview",
        source_id=rotated["source_id"],
        revision=rotated["revision"],
        sample_payload='{"temperature":null}',
    )
    assert [row["action"] for row in preview["result"]["outcomes"]] == ["unknown", "retain"]
    assert new.values["/temperature"] == 19
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == {"/temperature": 19, "/online": True}


async def test_overdue_and_independent_freshness(hass, entry_factory, hass_client, hass_ws_client):
    entry = entry_factory(local_only=True, stale_after=60, extra_source_data={"partial": True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources[SUB]
    ws = await hass_ws_client(hass)
    registry = er.async_get(hass)
    overdue = registry.async_get_entity_id("binary_sensor", DOMAIN, "test-source-id:update_overdue")
    assert overdue and registry.async_get(overdue).disabled
    registry.async_update_entity(overdue, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources[SUB]
    assert hass.states.get(overdue).state == "unknown"
    start = runtime.started_at

    def advance(seconds):
        runtime._cancel_stale_timer()
        runtime._async_stale(start + timedelta(seconds=seconds))

    with patch.object(dt_util, "utcnow", return_value=start + timedelta(seconds=61)) as now:
        advance(61)
        assert hass.states.get(overdue).state == "on"
        await runtime.async_accept_payload({"temperature": 1, "online": True})
        assert hass.states.get(overdue).state == "off"
        now.return_value = start + timedelta(seconds=101)
        await runtime.async_accept_payload({"temperature": 2})
        # Disabling partial mode only affects subsequent payloads.
        with patch.object(runtime, "config", {**runtime.config, "partial": False}), patch(
            "custom_components.http_data_bridge.data.async_call_later"
        ) as schedule:
            runtime._schedule_stale_timer()
            assert schedule.call_args.args[1] == 20
        now.return_value = start + timedelta(seconds=122)
        advance(122)
        source = await _first(ws)
        assert [f["available"] for f in source["fields"]] == [True, False]
        assert hass.states.get(source["fields"][1]["entity_id"]).state == "unavailable"
        assert not source["overdue"]
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        runtime = entry.runtime_data.sources[SUB]
        assert not runtime.field_fresh("/online")
        assert runtime.field_fresh("/temperature")
        now.return_value = start + timedelta(seconds=162)
        advance(162)
        assert hass.states.get(overdue).state == "on"


async def test_converted_states_and_change_only_attribute(hass, entry_factory, hass_ws_client):
    entry = entry_factory(
        local_only=True,
        extra_source_data={"partial": True, "changes_only": True},
        fields=[
            {
                "path": "/h",
                "platform": "sensor",
                "name": "Humidity",
                "preset": "humidity",
                "unit": "%",
                "conversion": "number",
            },
            {
                "path": "/door",
                "platform": "binary_sensor",
                "name": "Front",
                "preset": "door",
                "conversion": "on_off",
            },
            {"path": "/time", "platform": "sensor", "name": "Event", "preset": "timestamp"},
            {"path": "/a", "platform": "sensor", "name": "Details", "store_in_attribute": True},
        ],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    rt = entry.runtime_data.sources[SUB]
    await rt.async_accept_payload(
        {"h": "21.4", "door": "ON", "time": "2026-01-02T03:04:05Z", "a": {"n": 1}}
    )
    snapshot = await _first(ws)
    fields = snapshot["fields"]

    def states():
        return [hass.states.get(field["entity_id"]).state for field in fields]

    assert states()[:3] == ["21.4", "on", "2026-01-02T03:04:05+00:00"]
    assert [f["value"] for f in fields][:2] == [21.4, True]
    assert snapshot["example"]["body"]["door"] == "ON"
    original = states()[-1]
    with patch.object(dt_util, "utcnow", return_value=rt.last_received + timedelta(seconds=2)):
        await rt.async_accept_payload({"h": None, "door": None, "time": "bad", "a": {"n": 1}})
    assert states() == ["unknown", "unknown", "unavailable", original]
    with patch.object(dt_util, "utcnow", return_value=rt.last_received + timedelta(seconds=2)):
        await rt.async_accept_payload({"h": "bad", "door": 0, "a": {"n": 2}})
    assert states()[:2] == ["unavailable", "unavailable"]
    assert states()[-1] != original
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert states()[:2] == ["unavailable", "unavailable"]


@pytest.mark.parametrize(
    ("mode", "value", "expected"),
    [
        ("on_off", "off", False),
        ("true_false", "TRUE", True),
        ("zero_one", 0, False),
        ("zero_one", 1, True),
        ("number", "21.4", 21.4),
        ("number", "1e2", 100.0),
    ],
)
def test_opt_in_only(mode, value, expected):
    field = {"platform": "sensor" if mode == "number" else "binary_sensor", "conversion": mode}
    assert converted_value(field, value) == expected
    assert mapping_value_problem(field, value) is None
    assert converted_value({}, value) == value
    assert mapping_value_problem(field, "not a value")
    assert mapping_value_problem(field, None) is None


@pytest.mark.parametrize("name", PRESETS)
def test_unit_validation(name):
    for unit in PRESETS[name].units:
        field = {"platform": "sensor", "unit": unit}
        apply_preset(field, name)
        assert field["preset"] == name
    with pytest.raises(ValueError):
        apply_preset({"platform": "sensor", "unit": "invalid"}, name)
