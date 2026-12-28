"""Exercise real state transitions, edits, and HTTP while the Cloud provider waits."""

import asyncio
from datetime import timedelta
from types import MappingProxyType
from unittest.mock import patch

from test_cloudhooks import _fake_cloud
from test_flexible_sources import SUB, URL, _call, _first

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
    field = {"path": "/online", "platform": "binary_sensor", "name": "Connected"}
    for options in (
        {"preset": "door"},
        {"preset": "door", "conversion": "on_off"},
        {"conversion": "on_off"},
    ):
        assert (await _save(ws, await _first(ws), fields=[field | options]))["success"]
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state.state == "on"
        assert state.attributes.get("device_class") == options.get("preset")
        assert er.async_get(hass).async_get(entity_id).original_device_class == options.get(
            "preset"
        )
    await entry.runtime_data.sources[SUB].async_accept_payload({"online": "ON"})
    assert hass.states.get(entity_id).state == "on"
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


async def test_unit_edit_before_first_legacy_load(
    hass, entry_factory, hass_ws_client, hass_storage
):
    """Edit an unloaded v1.3.0 source twice and retain only the compatible path."""
    assert await async_setup_component(hass, "http_data_bridge", {})
    entry = entry_factory(local_only=True)
    key = "http_data_bridge.test-source-id"
    hass_storage[key] = {
        "version": 1,
        "key": key,
        "data": {
            "values": {"/temperature": 20, "/online": True},
            "last_received": dt_util.utcnow().isoformat(),
        },
    }
    ws = await hass_ws_client(hass)
    field = {"path": "/temperature", "platform": "sensor", "name": "Temperature", "unit": "°F"}
    assert (await _save(ws, await _first(ws), fields=[field]))["success"]
    assert (await _save(ws, await _first(ws), name="Office"))["success"]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data.sources[SUB]
    assert runtime.values == {"/online": True}
    await runtime.async_accept_payload({"temperature": 68})
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == {"/temperature": 68}


async def test_edit_local_during_remote_reconciliation(
    hass, entry_factory, hass_ws_client, hass_client
):
    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    remote = ConfigSubentry(
        data=MappingProxyType(
            {
                **runtime.config,
                "source_id": "remote",
                "source_name": "Remote",
                "webhook_id": "remote-hook",
                "local_only": False,
            }
        ),
        subentry_type="source",
        title="Remote",
        unique_id=None,
    )
    assert hass.config_entries.async_add_subentry(entry, remote)
    await hass.async_block_till_done()
    cloud = _fake_cloud()
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(*args):
        started.set()
        await release.wait()
        raise TimeoutError()

    cloud.async_get_or_create_cloudhook.side_effect = hold
    hass.config.components.add("cloud")
    client = await hass_client()
    with patch(
        "custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud
    ):
        task = asyncio.create_task(entry.runtime_data.async_sync(reconcile_cloud=True))
        try:
            await asyncio.wait_for(started.wait(), 5)
            assert (await _save(ws, source, name="Renamed"))["success"]
            async with asyncio.timeout(3):
                while entry.runtime_data.sources[SUB] is runtime:
                    await asyncio.sleep(0.01)
            response = await client.post(URL, json={"temperature": 2})
            assert response.status == 200 and (await response.json())["matched"] == 1
            assert not release.is_set()
        finally:
            release.set()
            await task
        await hass.async_block_till_done()


async def test_failed_registration_is_fenced_and_retried(
    hass, entry_factory, hass_ws_client, hass_client
):
    from custom_components.http_data_bridge import data

    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    client = await hass_client()
    await runtime.async_accept_payload({"temperature": 30})
    register = data.webhook.async_register
    calls = []

    def fail_once(*args, **kwargs):
        if not calls:
            calls.append(True)
            raise RuntimeError("simulated transient registration failure")
        return register(*args, **kwargs)

    with (
        patch.object(data.webhook, "async_register", fail_once),
        patch.object(data, "async_call_later") as later,
    ):
        assert (await _save(ws, source, name="Renamed"))["success"]
        await hass.async_block_till_done()
        assert entry.runtime_data.sources[SUB] is runtime
        assert (await client.post(URL, json={"temperature": 10})).status == 503
        later.assert_called_once()
        assert later.call_args.args[1] == 10
        later.call_args.args[2](dt_util.utcnow())
        await hass.async_block_till_done()
    assert entry.runtime_data.sources[SUB].values == {"/temperature": 30}
    assert (await _first(ws))["endpoint_ready"]
    assert (await (await client.post(URL, json={"temperature": 31})).json())["ok"]


async def test_failed_edit_keeps_expiry_live(hass, entry_factory, hass_ws_client):
    from custom_components.http_data_bridge import data

    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client, stale_after=60)
    await runtime.async_accept_payload({"online": True})
    entity = source["fields"][1]["entity_id"]
    register = data.webhook.async_register

    def fail_edit(*args, **kwargs):
        if args[2] == "Edited":
            raise RuntimeError("registration failed")
        return register(*args, **kwargs)

    with patch.object(data.webhook, "async_register", fail_edit):
        assert (await _save(ws, source, name="Edited"))["success"]
        await hass.async_block_till_done()
        assert runtime._cancel_stale_timer is not None
        assert hass.states.get(entity).state == "on"
        expired = runtime.last_received + timedelta(seconds=61)
        with patch.object(dt_util, "utcnow", return_value=expired):
            runtime._cancel_stale_timer()
            runtime._async_stale(expired)
            assert hass.states.get(entity).state == "unavailable"
    await entry.runtime_data.async_sync()
    assert entry.runtime_data.sources[SUB] is not runtime
    assert runtime._retired and runtime._cancel_stale_timer is None


async def test_preview_during_handover(hass, entry_factory, hass_ws_client):
    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    started, release = asyncio.Event(), asyncio.Event()
    adding, finish = asyncio.Event(), asyncio.Event()
    flush = runtime.async_fence_and_flush
    add = entry.runtime_data._async_add_source_entities

    async def hold_add(key):
        adding.set()
        await finish.wait()
        await add(key)

    async def hold():
        started.set()
        await release.wait()
        await flush()

    async def preview(item):
        return await _call(
            ws,
            "source/preview",
            source_id=item["source_id"],
            revision=item["revision"],
            sample_payload='{"temperature":23}',
        )

    with (
        patch.object(runtime, "async_fence_and_flush", hold),
        patch.object(entry.runtime_data, "_async_add_source_entities", hold_add),
    ):
        try:
            assert (await _save(ws, source, name="Edited"))["success"]
            await asyncio.wait_for(started.wait(), 5)
            latest = await _first(ws)
            assert not latest["preview_ready"]
            assert (await preview(source))["error"]["code"] == "source_changed"
            assert (await preview(latest))["error"]["code"] == "source_loading"
            release.set()
            await asyncio.wait_for(adding.wait(), 5)
            assert not (await _first(ws))["preview_ready"]
            assert (await preview(latest))["error"]["code"] == "source_loading"
        finally:
            release.set()
            finish.set()
        await hass.async_block_till_done()
    assert (await _first(ws))["preview_ready"]
    assert (await preview(latest))["success"]


async def test_local_switch_then_delete_during_creation(hass, entry_factory, hass_ws_client):
    from custom_components.http_data_bridge.cleanup import cleanup_counts, pending_cleanup

    _entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    cloud = _fake_cloud()
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(*args):
        started.set()
        await release.wait()
        return "https://example.invalid/created"

    cloud.async_get_or_create_cloudhook.side_effect = hold
    cloud.async_delete_cloudhook.side_effect = [TimeoutError(), None]
    hass.config.components.add("cloud")
    with patch(
        "custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud
    ):
        try:
            assert (await _save(ws, source, local_only=False))["success"]
            await asyncio.wait_for(started.wait(), 5)
            assert (await _save(ws, await _first(ws), local_only=True))["success"]
            current = await _first(ws)
            result = await _call(
                ws, "source/delete", source_id=current["source_id"], revision=current["revision"]
            )
            assert result["success"]
        finally:
            release.set()
        await hass.async_block_till_done()
        cloud.async_delete_cloudhook.assert_awaited_once_with(hass, runtime.webhook_id)
        assert cleanup_counts(hass)["cloudhooks"] == 1
        await pending_cleanup(hass).async_run()
        assert cleanup_counts(hass)["cloudhooks"] == 0
        assert cloud.async_delete_cloudhook.await_count == 2


async def test_strict_sender_after_removing_conversions(hass, entry_factory, hass_ws_client):
    temp = {"path": "/temp", "name": "Temp", "platform": "sensor", "unit": "°C"}
    door = {"path": "/door", "name": "Door", "platform": "binary_sensor"}
    entry, ws, _, source = await _setup(
        hass,
        entry_factory,
        hass_ws_client,
        fields=[dict(temp, conversion="number"), dict(door, conversion="on_off")],
        extra_source_data={
            "field_shapes": {"/temp": ["object", "string"], "/door": ["object", "string"]}
        },
    )
    assert source["example"]["body"] == {"temp": "21.4", "door": "ON"}
    reply = await _save(ws, source, fields=[temp, door])
    assert reply["success"], reply
    await hass.async_block_till_done()
    example = reply["result"]["example"]["body"]
    assert (await _first(ws))["example"]["body"] == example
    runtime = entry.runtime_data.sources[SUB]
    assert await runtime.async_accept_payload(example)
    assert runtime.last_request["unmatched"] == {}
    assert example == {"temp": 21.5, "door": True}


async def test_entity_retry_preserves_handler_and_readings(
    hass, entry_factory, hass_ws_client, hass_client
):
    from homeassistant.helpers.entity_platform import EntityPlatform

    from custom_components.http_data_bridge import data

    entry, ws, old, source = await _setup(hass, entry_factory, hass_ws_client)
    manager = entry.runtime_data
    await old.async_accept_payload({"temperature": 17, "online": True})
    client = await hass_client()
    add_entities = EntityPlatform.async_add_entities
    failures = []

    async def transient(platform, entities, *args, **kwargs):
        if platform.domain == "sensor" and not failures:
            failures.append(True)
            raise OSError("Temporary platform failure")
        await add_entities(platform, entities, *args, **kwargs)

    field = {"path": "/temperature", "name": "Temp", "platform": "sensor", "unit": "°F"}
    with (
        patch.object(EntityPlatform, "async_add_entities", transient),
        patch.object(data, "async_call_later", wraps=data.async_call_later) as later,
    ):
        assert (await _save(ws, source, fields=[field]))["success"]
        await hass.async_block_till_done()
        current = manager.sources[SUB]
        assert failures and current.webhook_registered
        assert not (await _first(ws))["preview_ready"]
        response = await client.post(URL, json={"temperature": 68, "online": False})
        assert (await response.json())["matched"] == 2
        assert hass.states.get(source["fields"][1]["entity_id"]).state == "off"
        assert manager._cancel_retry is not None
        manager._cancel_retry()
        later.call_args.args[2](dt_util.utcnow())
        await hass.async_block_till_done()
        assert manager.sources[SUB] is current
        assert (await _first(ws))["preview_ready"]
        assert hass.states.get(source["fields"][0]["entity_id"]).state == "68"


async def test_unit_round_trip_before_reload(hass, entry_factory, hass_ws_client):
    """Returning to the original unit must not revive the pre-edit reading."""
    entry, ws, runtime, _source = await _setup(hass, entry_factory, hass_ws_client)
    await runtime.async_accept_payload({"temperature": 20, "online": True})
    assert await hass.config_entries.async_unload(entry.entry_id)
    field = {"path": "/temperature", "platform": "sensor", "name": "Temperature"}
    for unit in ("°F", "°C"):
        reply = await _save(ws, await _first(ws), fields=[{**field, "unit": unit}])
        assert reply["success"], reply
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    current = entry.runtime_data.sources[SUB]
    assert current.values == {"/online": True}
    await current.async_accept_payload({"temperature": 21})
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == {"/temperature": 21}


async def test_removed_mapping_readded_before_reload(hass, entry_factory, hass_ws_client):
    """A new mapping at an old path cannot inherit its removed predecessor's data."""
    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    await runtime.async_accept_payload({"temperature": 20, "online": True})
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await _save(ws, source, remove_paths=["/online"]))["success"]
    sample = await _call(ws, "source/prepare_sample", sample_payload='{"online":false}')
    reply = await _save(
        ws, await _first(ws), replace_mappings=True, draft_id=sample["result"]["draft_id"],
        fields=[{"path": "/online", "platform": "binary_sensor", "name": "New online"}],
    )
    assert reply["success"], reply
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.sources[SUB].values == {"/temperature": 20}


async def test_unit_round_trip_before_live_handover(hass, entry_factory, hass_ws_client):
    """Two pending edits can be applied in a single runtime handover."""
    entry, ws, runtime, source = await _setup(hass, entry_factory, hass_ws_client)
    await runtime.async_accept_payload({"temperature": 20, "online": True})
    field = {"path": "/temperature", "platform": "sensor", "name": "Temperature"}
    async with entry.runtime_data.lock:
        for unit in ("°F", "°C"):
            reply = await _save(ws, await _first(ws), fields=[{**field, "unit": unit}])
            assert reply["success"], reply
    await hass.async_block_till_done()
    current = entry.runtime_data.sources[SUB]
    assert current.values == {"/online": True}
    assert hass.states.get(source["fields"][0]["entity_id"]).state == "unavailable"
    assert hass.states.get(source["fields"][1]["entity_id"]).state == "on"
