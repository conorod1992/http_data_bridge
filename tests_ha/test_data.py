"""Runtime data lifecycle tests for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

from aiohttp.web import Request, Response
import pytest

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.http_data_bridge.const import (
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_WEBHOOK_ID,
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    PLATFORM_SENSOR,
    SUBENTRY_TYPE_SOURCE,
)
from custom_components.http_data_bridge.data import (
    HttpDataBridgeManager,
    HttpDataBridgeRuntime,
)


async def _runtime_from_entry(hass: HomeAssistant, entry_factory) -> HttpDataBridgeRuntime:
    entry = entry_factory()
    subentry = entry.subentries["test-source-subentry"]
    return HttpDataBridgeRuntime(hass, entry, subentry)


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_manager_setup_rolls_back_earlier_sources_if_later_source_fails(
    hass: HomeAssistant,
    entry_factory,
    error,
) -> None:
    """A partial parent setup must not leave already registered webhooks behind."""
    entry = entry_factory()
    first = entry.subentries["test-source-subentry"]
    second_data = dict(first.data)
    second_data.update(
        {
            CONF_SOURCE_ID: "second-source-id",
            CONF_SOURCE_NAME: "Second source",
            CONF_WEBHOOK_ID: "second-webhook-id",
        }
    )
    second = ConfigSubentry(
        data=MappingProxyType(second_data),
        subentry_type=SUBENTRY_TYPE_SOURCE,
        title="Second source",
        unique_id=None,
    )
    hass.config_entries.async_add_subentry(entry, second)

    manager = HttpDataBridgeManager(hass, entry)
    with patch(
        "custom_components.http_data_bridge.data.HttpDataBridgeRuntime.async_load",
        new_callable=AsyncMock,
        side_effect=[
            None,
            error("second source setup failed"),
        ],
    ), pytest.raises(error, match="second source setup failed"):
        await manager.async_setup()
    assert not manager.sources and not manager.starting

    async def _probe_handler(
        _hass: HomeAssistant, _webhook_id: str, _request: Request
    ) -> Response:
        return Response()

    # Registration succeeds only if rollback unregistered the first source.
    webhook.async_register(
        hass,
        DOMAIN,
        "rollback probe",
        "test-http-data-bridge-webhook",
        _probe_handler,
        local_only=True,
        allowed_methods={"POST"},
    )
    webhook.async_unregister(hass, "test-http-data-bridge-webhook")


async def test_shutdown_flushes_current_selected_view(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Unload should consume pending writes before replacement runtime loads."""
    runtime = await _runtime_from_entry(hass, entry_factory)
    runtime.values = {"/temperature": 21.4}
    runtime.last_received = dt_util.utcnow()

    with patch.object(runtime._store, "async_save", new_callable=AsyncMock) as save:
        await runtime.async_shutdown()

    save.assert_awaited_once()
    payload = save.await_args.args[0]
    assert payload["values"] == {"/temperature": 21.4}
    assert payload["last_received"] == runtime.last_received.isoformat()


async def test_shutdown_without_received_data_does_not_create_storage(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """An unused source should not create an empty storage file merely on unload."""
    runtime = await _runtime_from_entry(hass, entry_factory)

    with patch.object(runtime._store, "async_save", new_callable=AsyncMock) as save:
        await runtime.async_shutdown()

    save.assert_not_awaited()


async def test_selected_values_restore_after_parent_reload(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Stable source IDs should restore selected data after parent reload."""
    entry = entry_factory()
    subentry = entry.subentries["test-source-subentry"]
    runtime = HttpDataBridgeRuntime(hass, entry, subentry)
    await runtime.async_accept_payload({"temperature": 22.5, "online": True})
    received_at = runtime.last_received
    assert received_at is not None
    await runtime.async_shutdown()

    replacement = HttpDataBridgeRuntime(hass, entry, subentry)
    await replacement.async_load()
    assert replacement.values == {"/temperature": 22.5, "/online": True}
    assert replacement.last_received == received_at
    await replacement.async_shutdown()


async def test_attribute_backed_structured_value_restores_after_reload(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Only explicitly mapped structured JSON should survive a runtime reload."""
    fields = [
        {
            FIELD_PATH: "/details",
            FIELD_NAME: "Details",
            FIELD_PLATFORM: PLATFORM_SENSOR,
            FIELD_STORE_IN_ATTRIBUTE: True,
        }
    ]
    entry = entry_factory(fields=fields)
    subentry = entry.subentries["test-source-subentry"]
    runtime = HttpDataBridgeRuntime(hass, entry, subentry)
    await runtime.async_accept_payload(
        {
            "details": {"status": "ok", "items": [1, 2, 3]},
            "unmapped": {"secret": "do not persist"},
        }
    )
    received_at = runtime.last_received
    await runtime.async_shutdown()

    replacement = HttpDataBridgeRuntime(hass, entry, subentry)
    await replacement.async_load()
    assert replacement.values == {
        "/details": {"status": "ok", "items": [1, 2, 3]}
    }
    assert replacement.last_received == received_at
    await replacement.async_shutdown()


async def test_disabled_source_is_unavailable_even_with_restored_data(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Source-level disable semantics should survive consolidation into one parent."""
    runtime = await _runtime_from_entry(
        hass,
        lambda **kwargs: entry_factory(enabled=False, **kwargs),
    )
    runtime.values = {"/temperature": 21.4}
    runtime.last_received = dt_util.utcnow()
    assert runtime.available is False


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"last_received": None}, {}),
        ({"last_received": "2026-02-31T12:00:00Z"}, {}),
        ({"units": []}, {}),
        ({"field_versions": {}}, {}),
        ({"field_versions": []}, {}),
        (
            {
                "units": {"/temperature": "°C", "/online": None},
                "field_versions": {"/temperature": "retired"},
                "field_times": {
                    "/temperature": "2026-01-02T03:04:05Z",
                    "/online": "2026-01-02T03:04:05Z",
                },
            },
            {"/online": True},
        ),
        ({"units": {"/temperature": "°C", "/online": None}}, {}),
        (
            {
                "units": {"/temperature": "°C"},
                "field_times": {
                    "/temperature": "2026-01-02T03:04:05Z",
                    "/online": "2026-01-02T03:04:05Z",
                },
            },
            {"/temperature": 21},
        ),
        ({"field_times": []}, {}),
        (
            {"field_times": {"/temperature": "2026-01-02T03:04:05Z", "/online": "invalid"}},
            {"/temperature": 21},
        ),
        ({"changed_at": None}, {"/temperature": 21, "/online": True}),
    ],
)
async def test_damaged_snapshot_cannot_refresh_an_undated_reading(
    hass,
    entry_factory,
    metadata,
    expected,
):
    entry = entry_factory(local_only=True, extra_source_data={"partial": True})
    runtime = HttpDataBridgeRuntime(hass, entry, entry.subentries["test-source-subentry"])
    stored = {
        "values": {"/temperature": 21, "/online": True},
        "last_received": dt_util.utcnow().isoformat(),
        **metadata,
    }
    with patch.object(type(runtime._store), "async_load", return_value=stored):
        await runtime.async_load()
    try:
        assert await runtime.async_accept_payload({})
        assert runtime.values == expected
        assert runtime.field_fresh("/online") == ("/online" in expected)
        assert set(runtime.changed_at) == set(expected)
    finally:
        await runtime.async_shutdown()


@pytest.mark.parametrize("stage", ["platform", "frontend", "sync"])
async def test_interrupted_entry_setup_allows_immediate_retry(hass, entry_factory, stage):
    """A failed parent must leave neither live handlers nor timers."""
    from custom_components import http_data_bridge as bridge

    entry = entry_factory(local_only=True, stale_after=120)
    with (
        patch.object(hass.config_entries, "async_forward_entry_setups") as forward,
        patch.object(hass.config_entries, "async_unload_platforms") as unload,
        patch.object(bridge, "async_register_frontend") as frontend,
        patch.object(HttpDataBridgeManager, "matches_configured_sources", return_value=False),
        patch.object(HttpDataBridgeManager, "async_sync") as sync,
    ):
        if stage == "platform":
            unload.side_effect = RuntimeError("partial platform cleanup failed")
        failure = asyncio.CancelledError if stage != "frontend" else RuntimeError
        {"platform": forward, "frontend": frontend, "sync": sync}[stage].side_effect = failure()
        with pytest.raises(failure):
            await bridge.async_setup_entry(hass, entry)
    manager = entry.runtime_data
    try:
        assert not manager.sources and not manager.starting
        retry = HttpDataBridgeManager(hass, entry)
        await retry.async_setup()
        await retry.async_shutdown()
    finally:
        await manager.async_shutdown()
