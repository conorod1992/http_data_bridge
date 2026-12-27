"""Exercise real state transitions, edits, and HTTP while the Cloud provider waits."""

import asyncio
from datetime import timedelta
from types import MappingProxyType
from unittest.mock import patch

from test_cloudhooks import _fake_cloud
from test_flexible_sources import SUB, _call, _first

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


async def _setup(hass, factory, wsfactory, **kwargs):
    entry = factory(local_only=True, **kwargs)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await wsfactory(hass)
    return entry, ws, entry.runtime_data.sources[SUB], await _first(ws)


async def _save(ws, source, **changes):
    settings = {
        "source_id": source["source_id"],
        "revision": source["revision"],
        "name": source["name"],
        "local_only": True,
        "enabled": True,
        "stale_after": source["stale_after"],
        "replace_mappings": False,
    }
    return await _call(ws, "source/save", **(settings | changes))


async def test_changed_unit_invalidates_stored_value(hass, entry_factory, hass_ws_client):
    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    await runtime.async_accept_payload({"temperature": 20, "online": True})
    entity_id = source["fields"][0]["entity_id"]
    reply = await _save(
        ws,
        source,
        partial=True,
        fields=[
            {"path": "/temperature", "name": "Temperature", "platform": "sensor", "unit": "°F"}
        ],
    )
    assert reply["success"], reply
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "unavailable"
    assert hass.states.get(source["fields"][1]["entity_id"]).state == "on"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.sources[SUB].async_accept_payload({"online": False})
    assert hass.states.get(entity_id).state == "unavailable"
    await entry.runtime_data.sources[SUB].async_accept_payload({"temperature": 68})
    assert hass.states.get(entity_id).state == "68"


async def test_nested_boolean_to_number_updates_attribute(hass, entry_factory, hass_ws_client):
    _entry, _ws, runtime, source = await _setup(
        hass,
        entry_factory,
        hass_ws_client,
        fields=[
            {"path": "/obj", "platform": "sensor", "name": "Object", "store_in_attribute": True}
        ],
        extra_source_data={"changes_only": True},
    )
    entity_id = source["fields"][0]["entity_id"]
    start = dt_util.utcnow()
    with patch.object(dt_util, "utcnow", return_value=start) as now:
        await runtime.async_accept_payload({"obj": {"val": True}})
        now.return_value = start + timedelta(milliseconds=10)
        await runtime.async_accept_payload({"obj": {"val": 1}})
        state = hass.states.get(entity_id)
        assert (
            runtime.changed_at["/obj"] == now.return_value
            and type(state.attributes["value"]["val"]) is int
        )


async def test_settings_and_sibling_edits_do_not_trigger_automation(
    hass, entry_factory, hass_ws_client
):

    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    entity_id = source["fields"][1]["entity_id"]
    await runtime.async_accept_payload({"online": True})
    fired = []
    unsub = hass.bus.async_listen("bridge_alert", fired.append)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "Monitor bridge",
                    "triggers": [{"trigger": "state", "entity_id": entity_id, "to": "on"}],
                    "actions": [{"event": "bridge_alert"}],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    assert not fired
    assert (await _save(ws, source, name="Renamed"))["success"]
    await hass.async_block_till_done()
    latest = await _first(ws)
    assert (await _save(ws, latest, rotate=True))["success"]
    await hass.async_block_till_done()
    latest = await _first(ws)
    assert (
        await _save(
            ws,
            latest,
            fields=[
                {"path": "/temperature", "platform": "sensor", "name": "Room temp", "unit": "°C"}
            ],
        )
    )["success"]
    await hass.async_block_till_done()
    latest = await _first(ws)
    assert (
        await _save(
            ws,
            latest,
            fields=[{"path": "/online", "platform": "binary_sensor", "name": "Connected"}],
        )
    )["success"]
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["friendly_name"] == "Renamed Connected"
    count = len(fired)
    await entry.runtime_data.sources[SUB].async_accept_payload({"online": False})
    await entry.runtime_data.sources[SUB].async_accept_payload({"online": True})
    await hass.async_block_till_done()
    unsub()
    assert len(fired) - count == 1
    assert count == 0


async def test_later_local_source_receives_while_cloud_waits(hass, entry_factory, hass_client):
    entry = entry_factory()
    other = ConfigSubentry(
        data=MappingProxyType(
            {
                **entry.subentries[SUB].data,
                "source_id": "second",
                "source_name": "Local",
                "webhook_id": "local_second",
                "local_only": True,
            }
        ),
        subentry_type="source",
        title="Local",
        unique_id=None,
    )
    assert hass.config_entries.async_add_subentry(entry, other)
    cloud = _fake_cloud()
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(*args):
        started.set()
        await release.wait()
        raise TimeoutError()

    cloud.async_get_or_create_cloudhook.side_effect = hold
    hass.config.components.add("cloud")
    with patch(
        "custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud
    ):
        task = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        await asyncio.wait_for(started.wait(), 5)
        try:
            client = await hass_client()
            resp = await client.post("/api/webhook/local_second", json={"temperature": 21})
            body = await resp.read()
        finally:
            release.set()
            assert await task
        await hass.async_block_till_done()
        assert resp.status == 200 and body and (await resp.json())["matched"] == 1
        assert entry.runtime_data.sources[other.subentry_id].values == {"/temperature": 21}


async def test_rename_preserves_overdue_before_first_post(hass, entry_factory, hass_ws_client):
    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client, stale_after=60)
    reg = er.async_get(hass)
    entity_id = reg.async_get_entity_id(
        "binary_sensor", "http_data_bridge", "test-source-id:update_overdue"
    )
    reg.async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources[SUB]
    start = runtime.started_at + timedelta(seconds=65)
    with patch.object(dt_util, "utcnow", return_value=start):
        runtime._cancel_stale_timer()
        runtime._async_stale(start)
        before = hass.states.get(entity_id).state
        assert (await _save(ws, source, name="Renamed"))["success"]
        await hass.async_block_till_done()
        after = hass.states.get(entity_id).state
        assert before == after == "on"
        assert (await _save(ws, await _first(ws), rotate=True))["success"]
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == "on"


async def test_power_unit_edit_never_scales_old_watts(hass, entry_factory, hass_ws_client):
    field = {"path": "/p", "platform": "sensor", "name": "Power", "preset": "power", "unit": "W"}
    _entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client, fields=[field])
    await runtime.async_accept_payload({"p": 750})
    entity_id = source["fields"][0]["entity_id"]
    assert (await _save(ws, source, fields=[dict(field, unit="kW")]))["success"]
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "unavailable"
