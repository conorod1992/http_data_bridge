"""Exercise real streaming requests, entry changes and disk-backed checkpoints."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from types import MappingProxyType
from unittest.mock import patch

import pytest

from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er

from custom_components.http_data_bridge import data, webhooks
from custom_components.http_data_bridge.const import DOMAIN

SUB = "test-source-subentry"
URL = "/api/webhook/test-http-data-bridge-webhook"


@pytest.fixture
def hass_config_dir(tmp_path):
    """Use a private on-disk HA configuration for each test."""
    (tmp_path / ".storage").mkdir(exist_ok=True)
    return str(tmp_path)


@pytest.fixture
def hass_storage():
    """Disable the pytest plugin's in-memory storage for this module."""
    return {}


async def _start(hass, entry_factory, **options):
    entry = entry_factory(local_only=True, **options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, entry.runtime_data.sources[SUB]


def _snapshot(path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))["data"]["values"]


async def test_clock_rollback_reschedules_expiry(hass, entry_factory):
    _, runtime = await _start(hass, entry_factory, stale_after=60)
    await runtime.async_accept_payload({"temperature": 42})
    runtime._cancel_stale_timer()
    with patch.object(data, "async_call_later") as later:
        runtime._async_stale(runtime.last_received)
        assert later.call_count == 1
        assert 0 < later.call_args.args[1] <= 60
        assert later.call_args.args[2] == runtime._async_stale


async def test_edit_does_not_interrupt_other_sources(hass, entry_factory, hass_client):
    """Pause a rename mid-swap. Another source must still ingest and publish."""
    entry, original = await _start(hass, entry_factory)
    registry = er.async_get(hass)
    original_id = registry.async_get_entity_id("sensor", DOMAIN, "test-source-id:/temperature")
    registry.async_update_entity(original_id, new_entity_id="sensor.custom_reading")
    other = ConfigSubentry(
        data=MappingProxyType(
            {
                **original.config,
                "source_id": "b",
                "source_name": "Second",
                "webhook_id": "second",
            }
        ),
        subentry_type="source",
        title="Second",
        unique_id=None,
    )
    assert hass.config_entries.async_add_subentry(entry, other)
    await hass.async_block_till_done()
    second = entry.runtime_data.sources[other.subentry_id]
    client = await hass_client()
    started, resume = asyncio.Event(), asyncio.Event()
    real_shutdown = original.async_fence_and_flush

    async def hold_flush():
        started.set()
        await resume.wait()
        await real_shutdown()

    with patch.object(original, "async_fence_and_flush", hold_flush):
        try:
            hass.config_entries.async_update_subentry(entry, original.subentry, title="Renamed")
            await asyncio.wait_for(started.wait(), 5)
            response = await client.post(URL, json={"temperature": 42})
            assert response.status == 503
            assert (await response.json())["error"] == "source_changed"
            response = await client.post("/api/webhook/second", json={"temperature": 24})
            assert (await response.json())["ok"] is True
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, "b:/temperature")
            assert hass.states.get(entity_id).state == "24"
        finally:
            resume.set()
        await hass.async_block_till_done()
    assert entry.runtime_data.sources[other.subentry_id] is second
    assert second.last_request["applied"] == 1
    assert entry.runtime_data.sources[SUB] is not original
    assert (await client.post(URL, json={"temperature": 3})).status == 200
    assert hass.states.get("sensor.custom_reading").state == "3"


@pytest.mark.parametrize("delete", [True, False])
async def test_late_post_cannot_write_after_retirement(
    hass, entry_factory, hass_client, delete, monkeypatch
):
    """Complete an actual split HTTP body only after removal or replacement."""
    monkeypatch.setattr(data, "STORAGE_SAVE_DELAY", 0.05)
    entry, runtime = await _start(hass, entry_factory, stale_after=90)
    path = Path(runtime._store.path)
    client = await hass_client()
    started, resume = asyncio.Event(), asyncio.Event()
    real_reader = webhooks.async_read_json_payload

    async def delayed_body():
        yield b'{"temperature":'
        await resume.wait()
        yield b"42}"

    async def observe(*args, **kwargs):
        started.set()
        return await real_reader(*args, **kwargs)

    with patch.object(webhooks, "async_read_json_payload", side_effect=observe):
        post = asyncio.ensure_future(client.post(URL, data=delayed_body()))
        try:
            await asyncio.wait_for(started.wait(), 5)
            if delete:
                assert hass.config_entries.async_remove_subentry(entry, SUB)
                async with asyncio.timeout(5):
                    while runtime.webhook_registered:
                        await asyncio.sleep(0.01)
            else:
                assert await hass.config_entries.async_reload(entry.entry_id)
                assert (await client.post(URL, json={"temperature": 12})).status == 200
        finally:
            resume.set()
        response = await post
    assert response.status == 503
    assert await response.json() == {"ok": False, "error": "source_changed"}
    assert runtime.last_received is None and runtime._cancel_stale_timer is None
    await asyncio.sleep(0.12)
    await hass.async_block_till_done()
    assert await hass.async_add_executor_job(_snapshot, path) == (
        None if delete else {"/temperature": 12}
    )


async def test_steady_updates_bound_disk_lag(hass, entry_factory, monkeypatch):
    """Require two distinct on-disk checkpoints without a quiet interval."""
    assert data.STORAGE_SAVE_DELAY == 10
    monkeypatch.setattr(data, "STORAGE_SAVE_DELAY", 0.2)
    entry, runtime = await _start(hass, entry_factory)
    path = Path(runtime._store.path)
    written = set()
    value = 0
    async with asyncio.timeout(5):
        while len(written) < 2:
            value += 1
            await runtime.async_accept_payload({"temperature": value})
            await asyncio.sleep(0.02)
            if snapshot := await hass.async_add_executor_job(_snapshot, path):
                written.add(snapshot["/temperature"])
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == {"/temperature": value}


async def test_integer_bounds_and_nested_snapshot_are_atomic(
    hass, entry_factory, hass_client, hass_ws_client
):
    """Never acknowledge a value which breaks the store or the admin socket."""
    entry, runtime = await _start(
        hass,
        entry_factory,
        fields=[
            {"path": "/temp", "name": "Temp", "platform": "sensor"},
            {"path": "/ids", "name": "IDs", "platform": "sensor", "store_in_attribute": True},
        ],
    )
    client = await hass_client()
    valid = {"ids": [-(2**63), 2**64 - 1], "temp": 14}
    assert (await client.post(URL, data=json.dumps(valid))).status == 200
    previous = runtime.last_received
    for literal in (str(-(2**63) - 1), str(2**64), "9" * 5000):
        response = await client.post(URL, data='{"temp":25,"ids":[{"id":' + literal + "}]}")
        assert response.status == 400
        assert (await response.json())["error"] == "integer_out_of_range"
        assert runtime.last_received == previous
        assert runtime.values == {"/temp": 14, "/ids": valid["ids"]}
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
    assert (await ws.receive_json())["success"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == runtime.values
    assert (await client.post(URL, json={"ids": [str(2**64)], "temp": 25})).status == 200
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == {"/temp": 25, "/ids": [str(2**64)]}


@pytest.mark.parametrize("delete", [False, True])
async def test_handover_drains_an_in_progress_disk_write(hass, entry_factory, monkeypatch, delete):
    """Stop a real executor write while a newer snapshot and a handover arrive."""
    monkeypatch.setattr(data, "STORAGE_SAVE_DELAY", 0.05)
    entry, runtime = await _start(hass, entry_factory)
    path = Path(runtime._store.path)
    writing, release = asyncio.Event(), threading.Event()
    real_write = type(runtime._store)._write_prepared_data

    def hold_first_write(store, *args, **kwargs):
        if store is runtime._store and not release.is_set():
            hass.loop.call_soon_threadsafe(writing.set)
            assert release.wait(10)
        real_write(store, *args, **kwargs)

    monkeypatch.setattr(type(runtime._store), "_write_prepared_data", hold_first_write)
    try:
        assert await runtime.async_accept_payload({"temperature": 10})
        await asyncio.wait_for(writing.wait(), 5)
        assert await runtime.async_accept_payload({"temperature": 20})
        if delete:
            assert hass.config_entries.async_remove_subentry(entry, SUB)
        else:
            hass.config_entries.async_update_subentry(entry, runtime.subentry, title="Renamed")
        async with asyncio.timeout(5):
            while not runtime._fenced:
                await asyncio.sleep(0.01)
        assert entry.runtime_data.sources.get(SUB) is runtime
    finally:
        release.set()
    await hass.async_block_till_done()
    if not delete:
        new = entry.runtime_data.sources[SUB]
        assert new is not runtime and new.values == {"/temperature": 20}
        assert await new.async_accept_payload({"temperature": 30})
        assert await hass.config_entries.async_reload(entry.entry_id)
    assert await hass.async_add_executor_job(_snapshot, path) == (
        None if delete else {"/temperature": 30}
    )


@pytest.mark.parametrize("failed", [False, True])
async def test_panel_deletion_without_live_source(hass, entry_factory, hass_ws_client, failed):
    """The admin socket can remove storage after unload or a failed setup."""
    entry, runtime = await _start(hass, entry_factory)
    path = Path(runtime._store.path)
    assert await runtime.async_accept_payload({"temperature": 19})
    assert await hass.config_entries.async_unload(entry.entry_id)
    if failed:
        with patch.object(
            data.HttpDataBridgeRuntime, "async_load", side_effect=ConfigEntryError("fixture")
        ):
            assert not await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_ERROR
    assert await hass.async_add_executor_job(_snapshot, path) == {"/temperature": 19}
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
    source = (await ws.receive_json())["result"]["sources"][0]
    await ws.send_json_auto_id(
        {
            "type": f"{DOMAIN}/source/delete",
            "source_id": runtime.source_id,
            "revision": source["revision"],
        }
    )
    assert (await ws.receive_json())["success"]
    await hass.async_block_till_done()
    assert await hass.async_add_executor_job(_snapshot, path) is None
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert not entry.runtime_data.sources


async def test_delete_while_unloading_a_later_source(hass, entry_factory):
    """Deletion after a writer drained must still remove its snapshot."""
    entry, first = await _start(hass, entry_factory)
    path = Path(first._store.path)
    assert await first.async_accept_payload({"temperature": 30})
    other = ConfigSubentry(
        data=MappingProxyType(
            {
                **first.config,
                "source_id": "other",
                "webhook_id": "other-hook",
            }
        ),
        subentry_type="source",
        title="Other",
        unique_id=None,
    )
    assert hass.config_entries.async_add_subentry(entry, other)
    await hass.async_block_till_done()
    second = entry.runtime_data.sources[other.subentry_id]
    started, resume = asyncio.Event(), asyncio.Event()
    real_shutdown = second.async_shutdown

    async def hold_second():
        started.set()
        await resume.wait()
        await real_shutdown()

    with patch.object(second, "async_shutdown", hold_second):
        task = hass.async_create_task(hass.config_entries.async_unload(entry.entry_id))
        try:
            await asyncio.wait_for(started.wait(), 5)
            assert await hass.async_add_executor_job(_snapshot, path) == {"/temperature": 30}
            assert hass.config_entries.async_remove_subentry(entry, SUB)
        finally:
            resume.set()
        assert await task
    await hass.async_block_till_done()
    assert await hass.async_add_executor_job(_snapshot, path) is None


async def test_edit_survives_failed_disk_flush_without_rereading(hass, entry_factory, hass_client):
    """A failed final write must not restore a prior checkpoint during handover."""
    from homeassistant.helpers.storage import Store, WriteError

    entry, runtime = await _start(hass, entry_factory)
    await runtime.async_accept_payload({"temperature": 10})
    await runtime._store.async_save(runtime._storage_payload())
    await runtime.async_accept_payload({"temperature": 30})
    original = Store._write_prepared_data
    failures = []

    def fail(store, *args, **kwargs):
        if store is runtime._store:
            failures.append(True)
            raise WriteError("simulated write failure")
        return original(store, *args, **kwargs)

    with (
        patch.object(Store, "_write_prepared_data", fail),
        patch.object(
            data.HttpDataBridgeRuntime, "async_load", side_effect=OSError("snapshot unavailable")
        ) as read,
    ):
        hass.config_entries.async_update_subentry(entry, runtime.subentry, title="Renamed")
        await hass.async_block_till_done()
        read.assert_not_called()
    current = entry.runtime_data.sources[SUB]
    assert failures and current is not runtime
    assert current.values == {"/temperature": 30}
    assert current.field_times == runtime.field_times
    assert current.changed_at == runtime.changed_at
    assert current._checkpoint_scheduled
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.sources[SUB].values == {"/temperature": 30}
    client = await hass_client()
    assert (await (await client.post(URL, json={"temperature": 31})).json())["ok"]


async def test_startup_read_error_requests_retry(hass, entry_factory):
    from homeassistant.exceptions import ConfigEntryNotReady
    from homeassistant.helpers.storage import Store

    entry = entry_factory(local_only=True)
    manager = data.HttpDataBridgeManager(hass, entry)
    with (
        patch.object(Store, "async_load", side_effect=OSError("temporary read failure")),
        pytest.raises(ConfigEntryNotReady),
    ):
        await manager.async_setup()
    assert not manager.sources and not manager.starting
    await manager.async_setup()
    assert manager.sources[SUB].webhook_registered
    await manager.async_shutdown()


async def test_failed_initial_sync_reloads_platforms_and_accepts_posts(
    hass, entry_factory, hass_client,
):
    """Retry through HA after real entity platforms were already forwarded."""
    entry = entry_factory(local_only=True, stale_after=120)
    with (
        patch.object(data.HttpDataBridgeManager, "matches_configured_sources", return_value=False),
        patch.object(data.HttpDataBridgeManager, "async_sync", side_effect=ConfigEntryError("fixture")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    response = await client.post(URL, json={"temperature": 22, "online": True})
    assert (await response.json())["matched"] == 2
    registry = er.async_get(hass)
    for platform, path, expected in (("sensor", "/temperature", "22"), ("binary_sensor", "/online", "on")):
        entity_id = registry.async_get_entity_id(platform, DOMAIN, f"test-source-id:{path}")
        assert hass.states.get(entity_id).state == expected
