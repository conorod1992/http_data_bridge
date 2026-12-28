"""Cloudhook URL/lifecycle tests for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from types import MappingProxyType
from unittest.mock import AsyncMock, Mock, call, patch

import pytest

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from custom_components.http_data_bridge.cleanup import cleanup_counts
from custom_components.http_data_bridge.const import (
    CONF_CLOUDHOOK_URL,
    CONF_ENABLED,
    CONF_FIELDS,
    CONF_LOCAL_ONLY,
    CONF_SAMPLE_METHOD,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_STALE_AFTER,
    CONF_WEBHOOK_ID,
    DOMAIN,
    FIELD_NAME,
    SAMPLE_METHOD_KEEP,
    STORAGE_VERSION,
    SUBENTRY_TYPE_SOURCE,
)
from custom_components.http_data_bridge.data import HttpDataBridgeManager
from custom_components.http_data_bridge.webhooks import (
    async_delete_cloudhook,
    async_resolve_webhook_url,
)


def _fake_cloud(*, connected: bool = True, cloudhook_url: str | None = None) -> Mock:
    """Return the small Home Assistant Cloud surface the integration needs."""
    cloud = Mock()
    cloud.CloudNotAvailable = RuntimeError
    cloud.async_active_subscription.return_value = True
    cloud.async_is_connected.return_value = connected
    cloud.async_get_or_create_cloudhook = AsyncMock(return_value=cloudhook_url)
    cloud.async_delete_cloudhook = AsyncMock()
    return cloud


async def test_remote_url_falls_back_when_cloud_disconnected(
    hass: HomeAssistant,
) -> None:
    """Cloud being temporarily unavailable should not prevent source setup."""
    hass.config.components.add("cloud")
    cloud = _fake_cloud(connected=False)
    with (
        patch(
            "custom_components.http_data_bridge.webhooks._get_cloud_component",
            return_value=cloud,
        ),
        patch(
            "custom_components.http_data_bridge.webhooks.webhook.async_generate_url",
            return_value="https://ha.example/api/webhook/example",
        ) as generate_url,
    ):
        url, cloudhook, created = await async_resolve_webhook_url(
            hass,
            {CONF_WEBHOOK_ID: "example", CONF_LOCAL_ONLY: False},
        )

    assert url == "https://ha.example/api/webhook/example"
    assert cloudhook is None
    assert created is False
    generate_url.assert_called_once()
    cloud.async_get_or_create_cloudhook.assert_not_awaited()


async def test_stored_cloudhook_is_reused_without_recreation(
    hass: HomeAssistant,
) -> None:
    """A persisted Nabu Casa URL should be stable across reloads."""
    hass.config.components.add("cloud")
    cloud = _fake_cloud()
    with patch(
        "custom_components.http_data_bridge.webhooks._get_cloud_component",
        return_value=cloud,
    ):
        url, cloudhook, created = await async_resolve_webhook_url(
            hass,
            {
                CONF_WEBHOOK_ID: "example",
                CONF_LOCAL_ONLY: False,
                CONF_CLOUDHOOK_URL: "https://hooks.nabu.casa/stable",
            },
        )

    assert url == "https://hooks.nabu.casa/stable"
    assert cloudhook == url
    assert created is False
    cloud.async_get_or_create_cloudhook.assert_not_awaited()


async def test_cloud_module_not_imported_when_cloud_component_is_absent(
    hass: HomeAssistant,
) -> None:
    """Normal webhook sources must not require Home Assistant Cloud dependencies."""
    with (
        patch(
            "custom_components.http_data_bridge.webhooks._get_cloud_component"
        ) as get_cloud,
        patch(
            "custom_components.http_data_bridge.webhooks.webhook.async_generate_url",
            return_value="https://ha.example/api/webhook/example",
        ),
    ):
        url, cloudhook, created = await async_resolve_webhook_url(
            hass,
            {CONF_WEBHOOK_ID: "example", CONF_LOCAL_ONLY: False},
        )

    assert url == "https://ha.example/api/webhook/example"
    assert cloudhook is None
    assert created is False
    get_cloud.assert_not_called()


async def test_manager_retries_and_clears_deferred_cloudhook_cleanup(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """A retained local-only cleanup marker should be retried on later setup."""
    entry = entry_factory(
        local_only=True,
        enabled=False,
        extra_source_data={CONF_CLOUDHOOK_URL: "https://hooks.nabu.casa/old"},
    )

    with patch(
        "custom_components.http_data_bridge.data.async_delete_cloudhook",
        new_callable=AsyncMock,
        side_effect=[False, True],
    ) as delete_cloudhook:
        first = HttpDataBridgeManager(hass, entry)
        await first.async_setup()
        await first.async_sync(reconcile_cloud=True)
        assert cleanup_counts(hass)["cloudhooks"] == 1
        assert (
            entry.subentries["test-source-subentry"].data[CONF_CLOUDHOOK_URL]
            == "https://hooks.nabu.casa/old"
        )
        await first.async_shutdown()

        second = HttpDataBridgeManager(hass, entry)
        await second.async_setup()
        await second.async_sync(reconcile_cloud=True)
        assert cleanup_counts(hass)["cloudhooks"] == 0
        assert CONF_CLOUDHOOK_URL not in entry.subentries["test-source-subentry"].data
        await second.async_shutdown()

    assert delete_cloudhook.await_count == 2


async def test_native_save_commits_before_cloud_cleanup_and_later_remote_save_recovers(
    hass: HomeAssistant, hass_ws_client, entry_factory,
) -> None:
    """A later remote save must not end up pointing at a deleted hook."""
    hass.config.components.add("cloud")
    old_url = "https://hooks.example/ORIGINAL_PLACEHOLDER"
    new_url = "https://hooks.example/REPLACEMENT_PLACEHOLDER"
    entry = entry_factory(extra_source_data={CONF_CLOUDHOOK_URL: old_url})
    source = entry.subentries["test-source-subentry"]
    cloud = _fake_cloud(cloudhook_url=new_url)
    deleting, finish_delete = asyncio.Event(), asyncio.Event()
    existing_hooks = {old_url}

    async def delete(_hass, _webhook_id):
        deleting.set()
        await finish_delete.wait()
        existing_hooks.discard(old_url)

    async def create(_hass, _webhook_id):
        existing_hooks.add(new_url)
        return new_url

    cloud.async_delete_cloudhook.side_effect = delete
    cloud.async_get_or_create_cloudhook.side_effect = create
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await entry.start_subentry_reconfigure_flow(hass, source.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={
                CONF_SOURCE_NAME: "Local source", CONF_SAMPLE_METHOD: SAMPLE_METHOD_KEEP,
                CONF_STALE_AFTER: 0, CONF_LOCAL_ONLY: True, CONF_ENABLED: True,
            },
        )
        pending = asyncio.create_task(hass.config_entries.subentries.async_configure(result["flow_id"], user_input={}))
        try:
            await asyncio.wait_for(deleting.wait(), timeout=5)
            committed_before_cleanup = source.data[CONF_LOCAL_ONLY]
            ws = await hass_ws_client(hass)
            await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
            current = (await ws.receive_json())["result"]["sources"][0]
            await ws.send_json_auto_id({
                "type": f"{DOMAIN}/source/save", "source_id": current["source_id"],
                "revision": current["revision"], "name": "Winning remote source",
                "enabled": True, "local_only": False, "stale_after": 73,
                "replace_mappings": False,
            })
            assert (await ws.receive_json())["success"]
        finally:
            finish_delete.set()
            outcome = await pending
        await hass.async_block_till_done()

    assert committed_before_cleanup
    assert outcome["reason"] == "reconfigure_successful"
    assert source.title == "Winning remote source"
    assert source.data[CONF_LOCAL_ONLY] is False and source.data[CONF_STALE_AFTER] == 73
    assert source.data[CONF_CLOUDHOOK_URL] == new_url and existing_hooks == {new_url}
    cloud.async_delete_cloudhook.assert_awaited_once_with(hass, "test-http-data-bridge-webhook")
    cloud.async_get_or_create_cloudhook.assert_awaited_once_with(hass, "test-http-data-bridge-webhook")


@pytest.mark.parametrize("local_only", [True, False])
async def test_runtime_cloud_operation_keeps_settings_edited_while_awaiting(
    hass: HomeAssistant, entry_factory, local_only,
) -> None:
    """Both awaited Cloud operations must write metadata against current data."""
    hass.config.components.add("cloud")
    placeholder = "https://hooks.example/PLACEHOLDER"
    entry = entry_factory(
        local_only=local_only,
        extra_source_data={CONF_CLOUDHOOK_URL: placeholder} if local_only else {},
    )
    source = entry.subentries["test-source-subentry"]
    operation_started, continue_operation = asyncio.Event(), asyncio.Event()
    cloud = _fake_cloud()

    async def wait_for_edit(_hass, _webhook_id):
        operation_started.set()
        await continue_operation.wait()
        return placeholder

    operation = cloud.async_delete_cloudhook if local_only else cloud.async_get_or_create_cloudhook
    operation.side_effect = wait_for_edit
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        try:
            await asyncio.wait_for(operation_started.wait(), timeout=5)
            fields = [{**source.data[CONF_FIELDS][0], FIELD_NAME: "Current temperature"}]
            hass.config_entries.async_update_subentry(
                entry, source, title="Winning source", data={
                    **source.data, CONF_SOURCE_NAME: "Winning source",
                    CONF_FIELDS: fields, CONF_STALE_AFTER: 73, CONF_ENABLED: False,
                },
            )
        finally:
            continue_operation.set()
            assert await setup
        await hass.async_block_till_done()

    assert source.title == "Winning source"
    assert source.data[CONF_SOURCE_NAME] == "Winning source"
    assert source.data[CONF_FIELDS] == fields and source.data[CONF_STALE_AFTER] == 73
    assert not source.data[CONF_ENABLED]
    assert source.data.get(CONF_CLOUDHOOK_URL) == (None if local_only else placeholder)
    assert not entry.runtime_data.sources[source.subentry_id].webhook_registered


@pytest.mark.parametrize("removed", [False, True])
async def test_runtime_reconciles_cloud_creation_when_the_source_changes(
    hass: HomeAssistant, hass_storage, entry_factory, removed: bool,
) -> None:
    """Track and remove a newly created hook when the source becomes local or is deleted."""
    hass.config.components.add("cloud")
    entry = entry_factory()
    source = entry.subentries["test-source-subentry"]
    store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.test-source-id")
    await store.async_save({"values": {"/temperature": 21}, "last_received": None})
    cloud = _fake_cloud()
    creating, finish_create = asyncio.Event(), asyncio.Event()

    async def create(_hass, _webhook_id):
        creating.set()
        await finish_create.wait()
        return "https://hooks.example/CREATED_PLACEHOLDER"

    cloud.async_get_or_create_cloudhook.side_effect = create
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        try:
            await asyncio.wait_for(creating.wait(), timeout=5)
            if removed:
                assert hass.config_entries.async_remove_subentry(entry, source.subentry_id)
            else:
                hass.config_entries.async_update_subentry(
                    entry, source, data={**source.data, CONF_LOCAL_ONLY: True},
                )
        finally:
            finish_create.set()
            assert await setup
        await hass.async_block_till_done()

    assert CONF_CLOUDHOOK_URL not in source.data
    cloud.async_delete_cloudhook.assert_awaited_once_with(hass, "test-http-data-bridge-webhook")
    if removed:
        assert store.key not in hass_storage
        assert source.subentry_id not in entry.runtime_data.sources
    else:
        assert source.data[CONF_LOCAL_ONLY] is True
        runtime = entry.runtime_data.sources[source.subentry_id]
        assert runtime.webhook_registered and runtime.local_only


@pytest.mark.parametrize("setup_fails", [False, True])
async def test_source_deleted_during_another_sources_cloud_setup_is_cleaned(
    hass: HomeAssistant, hass_storage, entry_factory, setup_fails: bool,
) -> None:
    """A failed background Cloud operation must not undo handler registration."""
    hass.config.components.add("cloud")
    entry = entry_factory()
    waiting_source = entry.subentries["test-source-subentry"]
    removed_source = ConfigSubentry(
        data=MappingProxyType({
            **waiting_source.data,
            CONF_SOURCE_ID: "removed-source",
            CONF_WEBHOOK_ID: "REMOVED_WEBHOOK_PLACEHOLDER",
            CONF_CLOUDHOOK_URL: "https://hooks.example/REMOVED_PLACEHOLDER",
        }),
        subentry_type=SUBENTRY_TYPE_SOURCE,
        title="Removed source",
        unique_id=None,
    )
    hass.config_entries.async_add_subentry(entry, removed_source)
    store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.removed-source")
    await store.async_save({"values": {"/temperature": 21}, "last_received": None})
    assert store.key in hass_storage

    creating, resume = asyncio.Event(), asyncio.Event()
    cloud = _fake_cloud(cloudhook_url="https://hooks.example/WAITING_PLACEHOLDER")
    cloud.CloudNotAvailable = ConnectionError

    async def create(_hass, _webhook_id):
        creating.set()
        await resume.wait()
        if setup_fails:
            raise RuntimeError("Simulated unexpected Cloud setup failure")
        return "https://hooks.example/WAITING_PLACEHOLDER"

    cloud.async_get_or_create_cloudhook.side_effect = create
    with (
        patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud),
        patch("custom_components.http_data_bridge.data.webhook.async_register", wraps=webhook.async_register) as register,
    ):
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        try:
            await asyncio.wait_for(creating.wait(), timeout=5)
            assert hass.config_entries.async_remove_subentry(entry, removed_source.subentry_id)
        finally:
            resume.set()
            was_loaded = await setup
        assert was_loaded
        await hass.async_block_till_done()

        assert (store.key in hass_storage, cloud.async_delete_cloudhook.await_count) == (False, 1)
        cloud.async_delete_cloudhook.assert_awaited_once_with(hass, "REMOVED_WEBHOOK_PLACEHOLDER")
        assert any(call.args[3] == "REMOVED_WEBHOOK_PLACEHOLDER" for call in register.call_args_list)
        assert removed_source.subentry_id not in entry.runtime_data.sources
        assert entry.runtime_data.sources[waiting_source.subentry_id].webhook_registered

        if not setup_fails:
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert store.key not in hass_storage
            cloud.async_delete_cloudhook.assert_awaited_once_with(hass, "REMOVED_WEBHOOK_PLACEHOLDER")


@pytest.mark.parametrize("cancelled", [False, True])
async def test_setup_rollback_after_deleted_source_cleanup_error(
    hass: HomeAssistant, hass_storage, entry_factory, caplog, cancelled: bool,
) -> None:
    hass.config.components.add("cloud")
    entry = entry_factory()
    waiting_source = entry.subentries["test-source-subentry"]
    removed = []
    for label in ("B", "C"):
        source_id = f"removed-{label}"
        subentry = ConfigSubentry(
            data=MappingProxyType({
                **waiting_source.data,
                CONF_SOURCE_ID: source_id,
                CONF_WEBHOOK_ID: f"{label}_WEBHOOK_PLACEHOLDER",
                CONF_CLOUDHOOK_URL: f"https://hooks.example/{label}_PLACEHOLDER",
            }),
            subentry_type=SUBENTRY_TYPE_SOURCE,
            title=f"Source {label}",
            unique_id=None,
        )
        hass.config_entries.async_add_subentry(entry, subentry)
        store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{source_id}")
        await store.async_save({"values": {"/temperature": 21}, "last_received": None})
        assert store.key in hass_storage
        removed.append((subentry, store.key))

    creating, resume = asyncio.Event(), asyncio.Event()
    setup_error = RuntimeError("Source A storage load failed")
    cloud = _fake_cloud()
    cloud.CloudNotAvailable = ConnectionError

    async def fail_load(_runtime):
        creating.set()
        await resume.wait()
        raise setup_error

    cleanup_error = asyncio.CancelledError("Rollback cancelled") if cancelled else OSError("Source B Cloud cleanup failed")
    cloud.async_delete_cloudhook.side_effect = [cleanup_error, None]
    with (
        patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud),
        patch("custom_components.http_data_bridge.data.webhook.async_register", wraps=webhook.async_register) as register,
        patch("custom_components.http_data_bridge.data.HttpDataBridgeRuntime.async_load", fail_load),
    ):
        manager = HttpDataBridgeManager(hass, entry)
        setup = asyncio.create_task(manager.async_setup())
        try:
            await asyncio.wait_for(creating.wait(), timeout=5)
            for subentry, _ in removed:
                assert hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
        finally:
            resume.set()
            expected = asyncio.CancelledError if cancelled else RuntimeError
            with pytest.raises(expected) as error:
                await setup

    register.assert_not_called()
    if cancelled:
        assert str(error.value) == "Rollback cancelled"
        cloud.async_delete_cloudhook.assert_awaited_once_with(hass, "B_WEBHOOK_PLACEHOLDER")
        return

    assert error.value is setup_error
    assert cloud.async_delete_cloudhook.await_args_list == [
        call(hass, "B_WEBHOOK_PLACEHOLDER"),
        call(hass, "C_WEBHOOK_PLACEHOLDER"),
    ]
    assert all(key not in hass_storage for _, key in removed)
    assert "Bridge Cloud cleanup deferred" in caplog.text
    assert "Source B Cloud cleanup failed" not in caplog.text
    assert hass_storage[f"{DOMAIN}.pending_cleanup"]["data"]["cloudhooks"] == [
        "B_WEBHOOK_PLACEHOLDER"
    ]


async def test_already_absent_cloudhook_counts_as_successful_cleanup(
    hass: HomeAssistant,
) -> None:
    """An already-deleted hook should not leave a permanent cleanup marker."""
    hass.config.components.add("cloud")
    cloud = _fake_cloud()
    cloud.async_delete_cloudhook.side_effect = ValueError

    with patch(
        "custom_components.http_data_bridge.webhooks._get_cloud_component",
        return_value=cloud,
    ):
        assert await async_delete_cloudhook(hass, "example") is True


async def test_cloud_timeout_and_reconnect_keep_local_handler(
    hass: HomeAssistant, hass_client, hass_ws_client, entry_factory,
) -> None:
    """Retry transient hook failures on connection without reloading sources."""
    entry = entry_factory(local_only=True)
    original = entry.subentries["test-source-subentry"]
    remote = ConfigSubentry(
        data=MappingProxyType({
            **original.data, CONF_SOURCE_ID: "remote", CONF_WEBHOOK_ID: "remote-hook",
            CONF_LOCAL_ONLY: False,
        }),
        subentry_type=SUBENTRY_TYPE_SOURCE, title="Remote", unique_id=None,
    )
    hass.config_entries.async_add_subentry(entry, remote)
    cloud = _fake_cloud()
    cloud.async_get_or_create_cloudhook.side_effect = [
        TimeoutError(), "https://hooks.example/remote",
    ]
    hass.config.components.add("cloud")
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_client()
        runtime = entry.runtime_data.sources[original.subentry_id]
        assert CONF_CLOUDHOOK_URL not in remote.data
        response = await client.post("/api/webhook/test-http-data-bridge-webhook", json={"online": True})
        assert (await response.json())["ok"] is True
        reconnect = cloud.async_listen_connection_change.call_args.args[1]
        await reconnect(None)
        await hass.async_block_till_done()
        assert remote.data[CONF_CLOUDHOOK_URL] == "https://hooks.example/remote"
        assert entry.runtime_data.sources[original.subentry_id] is runtime
        assert runtime.values == {"/online": True}
        cloud.async_is_connected.return_value = False
        ws = await hass_ws_client(hass)
        await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
        source = (await ws.receive_json())["result"]["sources"][1]
        assert source["endpoint_ready"] and not source["uses_cloudhook"]
        assert source["webhook_url"] != remote.data[CONF_CLOUDHOOK_URL]


@pytest.mark.parametrize("unloaded", [True, False])
async def test_source_cleanup_retries_after_reload(
    hass: HomeAssistant, entry_factory, hass_storage, hass_ws_client, unloaded: bool,
) -> None:
    """Exercise native removal while active or unloaded and retry from storage."""
    from custom_components.http_data_bridge.cleanup import pending_cleanup

    cloud = _fake_cloud()
    cloud.async_delete_cloudhook.side_effect = TimeoutError()
    hass.config.components.add("cloud")
    entry = entry_factory(extra_source_data={CONF_CLOUDHOOK_URL: "https://hooks.example/one"})
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        assert await hass.config_entries.async_setup(entry.entry_id)
        runtime = entry.runtime_data.sources["test-source-subentry"]
        await runtime.async_accept_payload({"temperature": 42})
        if unloaded:
            assert await hass.config_entries.async_unload(entry.entry_id)
            assert runtime._store.key in hass_storage
        assert hass.config_entries.async_remove_subentry(entry, runtime.subentry.subentry_id)
        await hass.async_block_till_done()
        assert runtime._store.key not in hass_storage
        cloud.async_delete_cloudhook.assert_awaited_once_with(hass, runtime.webhook_id)
        assert pending_cleanup(hass).counts == {"cloudhooks": 1, "stores": 0}
        assert hass_storage[f"{DOMAIN}.pending_cleanup"]["data"] == {
            "cloudhooks": [runtime.webhook_id], "stores": [],
        }
        ws = await hass_ws_client(hass)
        await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
        status = (await ws.receive_json())["result"]
        assert status["pending_cleanup"] == {"cloudhooks": 1, "stores": 0}
        assert runtime.webhook_id not in str(status)

        # Simulate the in-memory queue being lost between sessions.
        del hass.data[DOMAIN]["cleanup"]
        cloud.async_delete_cloudhook.side_effect = None
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert cloud.async_delete_cloudhook.await_count == 2
        assert pending_cleanup(hass).counts == {"cloudhooks": 0, "stores": 0}
        await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
        assert not any((await ws.receive_json())["result"]["pending_cleanup"].values())


async def test_storage_cleanup_failure_retries_without_stranding_handlers(
    hass: HomeAssistant, entry_factory, hass_storage,
) -> None:
    """A filesystem failure must not block other source edits or final unload."""
    from custom_components.http_data_bridge.cleanup import pending_cleanup

    entry = entry_factory(local_only=True)
    original = entry.subentries["test-source-subentry"]
    other = ConfigSubentry(
        data=MappingProxyType({
            **original.data, CONF_SOURCE_ID: "second", CONF_WEBHOOK_ID: "other-hook",
        }), subentry_type=SUBENTRY_TYPE_SOURCE, title="Other", unique_id=None,
    )
    hass.config_entries.async_add_subentry(entry, other)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = entry.runtime_data.sources[original.subentry_id]
    second = entry.runtime_data.sources[other.subentry_id]
    await runtime.async_accept_payload({"temperature": 12})
    with patch.object(Store, "async_remove", side_effect=OSError()):
        assert hass.config_entries.async_remove_subentry(entry, original.subentry_id)
        await hass.async_block_till_done()
        assert pending_cleanup(hass).counts["stores"] == 1
        assert not runtime.webhook_registered and second.webhook_registered
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert not second.webhook_registered
    await pending_cleanup(hass).async_run()
    assert pending_cleanup(hass).counts["stores"] == 0
    assert runtime._store.key not in hass_storage


async def test_expired_cloud_subscription_does_not_advertise_saved_hook(hass):
    """Stored URLs are only a candidate while Cloud can serve them."""
    hass.config.components.add("cloud")
    cloud = _fake_cloud()
    cloud.async_active_subscription.return_value = False
    data = {CONF_WEBHOOK_ID: "one", CONF_CLOUDHOOK_URL: "https://hooks.example/one"}
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        url, hook, created = await async_resolve_webhook_url(hass, data)
    assert url.endswith("/api/webhook/one")
    assert hook is None and not created
    cloud.async_get_or_create_cloudhook.assert_not_awaited()


async def test_late_cloud_start_and_bounded_timeout_while_local_source_runs(
    hass, entry_factory, hass_client, monkeypatch,
):
    """A later Cloud setup retries the remote path without interrupting local POSTs."""
    entry = entry_factory(local_only=True)
    original = entry.subentries["test-source-subentry"]
    remote = ConfigSubentry(
        data=MappingProxyType({
            **original.data, CONF_SOURCE_ID: "second", CONF_WEBHOOK_ID: "second",
            CONF_LOCAL_ONLY: False,
        }), subentry_type=SUBENTRY_TYPE_SOURCE, title="Remote", unique_id=None,
    )
    assert hass.config_entries.async_add_subentry(entry, remote)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_client()
    runtime = entry.runtime_data.sources[original.subentry_id]
    cloud = _fake_cloud()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def stalled(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    cloud.async_get_or_create_cloudhook.side_effect = stalled
    monkeypatch.setattr("custom_components.http_data_bridge.webhooks._CLOUD_TIMEOUT", 0.3)
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        hass.config.components.add("cloud")
        hass.bus.async_fire(EVENT_COMPONENT_LOADED, {"component": "cloud"})
        await asyncio.wait_for(started.wait(), 5)
        for temp in range(10):
            response = await client.post("/api/webhook/test-http-data-bridge-webhook", json={"temperature": temp})
            assert response.status == 200 and (await response.json())["ok"] is True
            assert runtime.values == {"/temperature": temp}
        await asyncio.wait_for(cancelled.wait(), 5)
        assert CONF_CLOUDHOOK_URL not in remote.data
        assert entry.runtime_data.sources[remote.subentry_id].webhook_registered
        cloud.async_get_or_create_cloudhook.side_effect = None
        cloud.async_get_or_create_cloudhook.return_value = "https://hooks.example/restored"
        await cloud.async_listen_connection_change.call_args.args[1](None)
        await hass.async_block_till_done()
        assert remote.data[CONF_CLOUDHOOK_URL] == "https://hooks.example/restored"
        assert entry.runtime_data.sources[original.subentry_id] is runtime


async def test_rotation_keeps_new_cloud_url_while_old_cleanup_retries(
    hass, entry_factory, hass_ws_client
):
    from custom_components.http_data_bridge.cleanup import pending_cleanup

    cloud = _fake_cloud(cloudhook_url="https://hooks.example/new")
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_create(*args):
        started.set()
        await release.wait()
        return "https://hooks.example/new"

    cloud.async_get_or_create_cloudhook.side_effect = delayed_create
    cloud.async_delete_cloudhook.side_effect = TimeoutError()
    hass.config.components.add("cloud")
    entry = entry_factory(extra_source_data={CONF_CLOUDHOOK_URL: "https://hooks.example/old"})
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        assert await hass.config_entries.async_setup(entry.entry_id)
        old = entry.runtime_data.sources["test-source-subentry"].webhook_id
        ws = await hass_ws_client(hass)
        await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
        source = (await ws.receive_json())["result"]["sources"][0]
        await ws.send_json_auto_id({
            "type": f"{DOMAIN}/source/save", "source_id": source["source_id"],
            "revision": source["revision"], "name": source["name"], "enabled": True,
            "local_only": False, "stale_after": 0, "replace_mappings": False, "rotate": True,
        })
        try:
            assert (await ws.receive_json())["result"]["url_provisional"]
            await asyncio.wait_for(started.wait(), 5)
            await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
            pending = (await ws.receive_json())["result"]["sources"][0]
            assert pending["url_provisional"] and not pending["endpoint_ready"]
        finally:
            release.set()
        await hass.async_block_till_done()
        await ws.send_json_auto_id({"type": f"{DOMAIN}/sources"})
        ready = (await ws.receive_json())["result"]["sources"][0]
        assert ready["endpoint_ready"] and not ready["url_provisional"]
        assert ready["webhook_url"] == "https://hooks.example/new"
        runtime = entry.runtime_data.sources["test-source-subentry"]
        assert runtime.webhook_id != old
        assert runtime.subentry.data[CONF_CLOUDHOOK_URL] == "https://hooks.example/new"
        cloud.async_delete_cloudhook.assert_awaited_once_with(hass, old)
        queue = pending_cleanup(hass)
        assert queue.counts["cloudhooks"] == 1
        cloud.async_delete_cloudhook.side_effect = None
        await queue.async_run()
        assert queue.counts["cloudhooks"] == 0
        cloud.async_delete_cloudhook.assert_awaited_with(hass, old)


async def test_cleanup_read_failure_preserves_old_and_new_jobs(hass, hass_storage):
    from custom_components.http_data_bridge.cleanup import pending_cleanup

    queue = pending_cleanup(hass)
    key = queue._store.key
    hass_storage[key] = {"version": 1, "key": key, "data": {"cloudhooks": ["old"], "stores": []}}
    with patch.object(Store, "async_load", side_effect=OSError("temporary read failure")):
        await queue.async_run(hook="new", source="removed")
    assert queue.counts == {"cloudhooks": 1, "stores": 1}
    assert hass_storage[key]["data"]["cloudhooks"] == ["old"]
    await queue.async_run()
    assert hass_storage[key]["data"] == {"cloudhooks": ["new", "old"], "stores": []}
    cloud = _fake_cloud()
    hass.config.components.add("cloud")
    with patch(
        "custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud
    ):
        await queue.async_run()
    cloud.async_delete_cloudhook.assert_has_awaits(
        [call(hass, "old"), call(hass, "new")], any_order=True
    )
    assert queue.counts == {"cloudhooks": 0, "stores": 0}


async def test_periodic_cleanup_recovers_after_startup_read_error(hass, hass_storage):
    """Retry even when all pending work is on disk and the in-memory count is zero."""
    from custom_components.http_data_bridge import maintenance
    from custom_components.http_data_bridge.cleanup import pending_cleanup

    queue = pending_cleanup(hass)
    key = queue._store.key
    orphan = f"{DOMAIN}.orphan"
    hass_storage[orphan] = {"version": 1, "key": orphan, "data": {}}
    hass_storage[key] = {"version": 1, "key": key, "data": {"stores": ["orphan"]}}
    with patch.object(maintenance, "async_track_time_interval") as timer:
        maintenance.async_watch_sources(hass)
    with patch.object(Store, "async_load", side_effect=OSError("temporary read failure")):
        await queue.async_run()
    assert orphan in hass_storage and not any(queue.counts.values())
    await timer.call_args.args[1](None)
    assert orphan not in hass_storage
    assert hass_storage[key]["data"] == {"cloudhooks": [], "stores": []}


async def test_cleanup_rechecks_ownership_after_storage_io(hass, entry_factory):
    """An earlier deletion may yield long enough for a source to be restored."""
    from custom_components.http_data_bridge import cleanup

    async def restore_during_removal():
        entry_factory(webhook_id="restored")

    with (
        patch.object(Store, "async_remove", side_effect=restore_during_removal),
        patch.object(cleanup, "async_delete_cloudhook", return_value=True) as delete,
    ):
        queue = cleanup.pending_cleanup(hass)
        await queue.async_run(hook="restored", source="obsolete")
        delete.assert_not_awaited()
        assert not any(queue.counts.values())


@pytest.mark.parametrize("fail_at", [1, 2])
async def test_cleanup_write_failure_retries_without_losing_work(hass, hass_storage, fail_at):
    """A queue write failure must not stop deletion or leave stale disk records."""
    from custom_components.http_data_bridge.cleanup import pending_cleanup

    queue = pending_cleanup(hass)
    key = queue._store.key
    orphan = f"{DOMAIN}.orphan"
    hass_storage[orphan] = {"version": 1, "key": orphan, "data": {}}
    save = queue._store.async_save
    attempts = 0

    async def transient(data):
        nonlocal attempts
        attempts += 1
        if attempts == fail_at:
            raise OSError("temporarily unavailable")
        await save(data)

    with patch.object(queue._store, "async_save", side_effect=transient):
        await queue.async_run(source="orphan")
    assert orphan not in hass_storage
    await queue.async_run()
    assert hass_storage[key]["data"] == {"cloudhooks": [], "stores": []}
