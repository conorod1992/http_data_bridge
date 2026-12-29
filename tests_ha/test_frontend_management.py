"""Full frontend source-management contract tests for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from inspect import unwrap
import json
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

from aiohttp.test_utils import TestClient
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.http_data_bridge import frontend_management as management, webhooks
from custom_components.http_data_bridge.cleanup import pending_cleanup
from custom_components.http_data_bridge.const import (
    CONF_ENABLED,
    CONF_FIELD_SHAPES,
    CONF_FIELDS,
    CONF_LOCAL_ONLY,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_STALE_AFTER,
    CONF_WEBHOOK_ID,
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
)
from custom_components.http_data_bridge.webhooks import async_resolve_webhook_url


async def _ws_call(ws_client, payload: dict) -> dict:
    """Send one WebSocket command and return the full response."""
    await ws_client.send_json_auto_id(payload)
    return await ws_client.receive_json()


async def _webhook_ids(ws_client) -> set[str]:
    """Return currently registered webhook ids through HA's public admin API."""
    message = await _ws_call(ws_client, {"type": "webhook/list"})
    assert message["success"] is True
    return {str(item["webhook_id"]) for item in message["result"]}


async def _snapshot(ws, source_id="test-source-id"):
    result = await _ws_call(ws, {"type": f"{DOMAIN}/sources"})
    assert result["success"]
    return next(source for source in result["result"]["sources"] if source["source_id"] == source_id)


async def _paste(ws, payload):
    result = await _ws_call(ws, {
        "type": f"{DOMAIN}/source/prepare_sample", "sample_payload": payload,
    })
    assert result["success"]
    return result["result"]["draft_id"]


def _mapping(path, name, platform=PLATFORM_SENSOR, **options):
    return {FIELD_PATH: path, FIELD_NAME: name, FIELD_PLATFORM: platform, **options}


def _save_message(source=None, **options):
    return {
        "type": f"{DOMAIN}/source/save",
        "name": source["name"] if source else "Example source",
        "enabled": source["enabled"] if source else True,
        "local_only": source["local_only"] if source else True,
        "stale_after": source["stale_after"] if source else 0,
        "replace_mappings": False,
        **({"source_id": source["source_id"], "revision": source["revision"]} if source else {}),
        **options,
    }


async def test_two_admin_sessions_cannot_save_an_outdated_review(
    hass: HomeAssistant, hass_client, hass_ws_client, entry_factory,
) -> None:
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    session_a = await hass_ws_client(hass)
    session_b = await hass_ws_client(hass)
    initial = await _snapshot(session_a)
    draft = await _paste(session_a, '{"temperature":21,"online":true,"new":8}')
    addition = _mapping("/new", "New")
    try:
        # A reviewed adding /new and keeping both original entities.
        stale = _save_message(initial, replace_mappings=True, draft_id=draft, fields=[
            _mapping("/online", "Online", PLATFORM_BINARY_SENSOR),
            _mapping("/temperature", "Temperature", unit="°C"),
            addition,
        ])
        # B deliberately removes one mapping and changes another mapping and settings.
        saved = await _ws_call(session_b, _save_message(
            await _snapshot(session_b), name="Current source", stale_after=90,
            remove_paths=["/online"], fields=[_mapping("/temperature", "Current temperature", unit="°C")],
        ))
        assert saved["success"]
        response = await _ws_call(session_a, stale)
        assert not response["success"]
        assert response["error"]["code"] == "source_changed"
        assert (await _ws_call(session_a, _save_message(initial)))["error"]["code"] == "source_changed"
        # A stale confirmation (or an outdated client with no revision) must
        # not delete the source the other administrator just changed.
        deletion = {"type": f"{DOMAIN}/source/delete", "source_id": initial["source_id"]}
        assert not (await _ws_call(session_a, deletion))["success"]
        response = await _ws_call(session_a, {**deletion, "revision": initial["revision"]})
        assert response["error"]["code"] == "source_changed"
        await hass.async_block_till_done()
        current = await _snapshot(session_a)
        assert current["name"] == "Current source" and current["stale_after"] == 90
        assert [(field["path"], field["name"]) for field in current["fields"]] == [
            ("/temperature", "Current temperature"),
        ]

        # A can reuse the same draft after reviewing again. Live POSTs do not conflict.
        client = await hass_client()
        assert (await client.post(
            "/api/webhook/test-http-data-bridge-webhook", json={"temperature": 22},
        )).status == 200
        assert (await _snapshot(session_a))["revision"] == current["revision"]
        saved = await _ws_call(session_a, _save_message(
            current, replace_mappings=True, draft_id=draft, fields=[addition],
        ))
        assert saved["success"]
        await hass.async_block_till_done()
        latest = await _snapshot(session_b)
        assert latest["webhook_url"] == initial["webhook_url"]
        assert [(field["path"], field["name"]) for field in latest["fields"]] == [
            ("/temperature", "Current temperature"), ("/new", "New"),
        ]
    finally:
        await _ws_call(session_a, {"type": f"{DOMAIN}/source/draft/cancel", "draft_id": draft})


async def test_source_revision_is_checked_again_after_endpoint_lookup(
    hass: HomeAssistant, hass_ws_client, entry_factory,
) -> None:
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    session_a = await hass_ws_client(hass)
    session_b = await hass_ws_client(hass)
    initial = await _snapshot(session_a)
    resolving = asyncio.Event()
    resume = asyncio.Event()

    async def resolve(hass, data, **options):
        if data.get(CONF_SOURCE_NAME) == "Session A":
            resolving.set()
            await resume.wait()
        return await async_resolve_webhook_url(hass, data, **options)

    with patch("custom_components.http_data_bridge.frontend_management.async_resolve_webhook_url", side_effect=resolve):
        pending = asyncio.create_task(_ws_call(session_a, _save_message(initial, name="Session A")))
        try:
            await asyncio.wait_for(resolving.wait(), timeout=5)
            saved = await _ws_call(session_b, _save_message(initial, name="Session B"))
            assert saved["success"]
        finally:
            resume.set()
        response = await pending
        assert not response["success"] and response["error"]["code"] == "source_changed"
    await hass.async_block_till_done()
    assert (await _snapshot(session_a))["name"] == "Session B"


@pytest.mark.parametrize("capture", [False, True])
async def test_real_setup_example_projects_selected_paths_as_exact_json_text(
    hass: HomeAssistant, hass_client, hass_ws_client, entry_factory, capture,
) -> None:
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    raw = '{"temperature":21,"private_note":"NOT_FOR_SHARING","list":[0,{"id":9007199254740993,"other":"UNMAPPED"}],"group":{"decimal":1.234567890123456789,"label":"chosen group"}}'
    if capture:
        with patch("custom_components.http_data_bridge.frontend_management.webhook.async_generate_id", return_value="SETUP_PLACEHOLDER"):
            prepared = await _ws_call(ws, {"type": f"{DOMAIN}/source/capture/start", "local_only": True})
        draft = prepared["result"]["draft_id"]
        client = await hass_client()
        result = await client.post(urlsplit(prepared["result"]["capture_url"]).path, data=raw)
        assert result.status == 200 and (await result.json())["captured"]
    else:
        draft = await _paste(ws, raw)
    saved = await _ws_call(ws, _save_message(
        replace_mappings=True, draft_id=draft, use_sample_values=True,
        fields=[
            _mapping("/temperature", "Temperature"),
            _mapping("/list/1/id", "ID"),
            _mapping("/group", "Group", store_in_attribute=True),
        ],
    ))
    await hass.async_block_till_done()
    assert saved["success"]
    private = saved["result"]["sample_json"]
    assert "9007199254740993" in private and "9007199254740992" not in private
    assert "1.234567890123456789" in private
    assert json.loads(private) == {
        "temperature": 21, "list": [None, {"id": 9007199254740993}],
        "group": {"decimal": 1.2345678901234567, "label": "chosen group"},
    }
    assert "NOT_FOR_SHARING" not in str(saved["result"]) and "UNMAPPED" not in str(saved["result"])
    assert "chosen group" not in str(saved["result"]["example"])
    assert all("chosen group" not in str(source.data) for source in entry.subentries.values())


async def test_rediscovery_reports_null_shape_conflict_and_keeps_webhook_contract(
    hass: HomeAssistant, hass_client, hass_ws_client, entry_factory,
) -> None:
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)

    saved = await _ws_call(ws, _save_message(
        replace_mappings=True, draft_id=await _paste(ws, '{"vehicle":null}'),
        fields=[_mapping("/vehicle", "Vehicle")],
    ))
    assert saved["success"]
    await hass.async_block_till_done()
    async def current():
        return await _snapshot(ws, saved["result"]["source_id"])

    before = await current()
    client = await hass_client()
    url = urlsplit(before["webhook_url"]).path
    registry = er.async_get(hass)
    unique_id = f"{before['source_id']}:/vehicle"
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    registry_id = registry.async_get(entity_id).id

    result = await _ws_call(ws, _save_message(
        before, replace_mappings=True,
        draft_id=await _paste(ws, '{"vehicle":{"status":"ready"}}'),
        fields=[_mapping("/vehicle", "Vehicle"), _mapping("/vehicle/status", "Status")],
    ))
    assert result["success"]
    await hass.async_block_till_done()
    after = await current()
    example = after["example"]
    assert example["body"] == {"vehicle": None}
    assert example["conflicts"] == ["/vehicle/status"]
    assert after["webhook_url"] == before["webhook_url"]
    assert [field["path"] for field in after["fields"]] == ["/vehicle", "/vehicle/status"]
    assert registry.async_get(entity_id).id == registry_id

    response = await client.post(url, json=example["body"])
    assert response.status == 200 and (await response.json())["ok"] is True
    observed = (await current())["last_request"]
    assert observed["applied"] == 1 and observed["unmatched"] == {"1": "missing"}
    response = await client.post(url, json={"vehicle": {"status": "ready"}})
    assert response.status == 200 and (await response.json())["ok"] is True
    observed = (await current())["last_request"]
    assert observed["applied"] == 1 and observed["unmatched"] == {"0": "structured_value"}


async def test_sparse_rediscovery_and_everyday_edits_preserve_retained_entity_identity(
    hass: HomeAssistant, hass_client, hass_ws_client, entry_factory,
) -> None:
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    client: TestClient = await hass_client()
    url = "/api/webhook/test-http-data-bridge-webhook"
    await client.post(url, json={"temperature": 19, "online": True})
    registry = er.async_get(hass)
    temperature_id = registry.async_get_entity_id("sensor", DOMAIN, "test-source-id:/temperature")
    online_id = registry.async_get_entity_id("binary_sensor", DOMAIN, "test-source-id:/online")
    # A user-customized entity ID is where HA associates Recorder history.
    temperature = registry.async_update_entity(temperature_id, new_entity_id="sensor.lesson_temperature")
    online = registry.async_get(online_id)
    save = {
        "type": f"{DOMAIN}/source/save", "source_id": "test-source-id", "name": "Test source",
        "enabled": True, "local_only": True, "stale_after": 0, "revision": (await _snapshot(ws))["revision"],
    }
    draft = (await _ws_call(ws, {
        "type": f"{DOMAIN}/source/prepare_sample",
        "sample_payload": '{"online":"PRIVATE_EXAMPLE","new":7}',
    }))["result"]
    result = await _ws_call(ws, {
        **save, "replace_mappings": True, "draft_id": draft["draft_id"],
        "fields": [
            {FIELD_PATH: "/new", FIELD_NAME: "New", FIELD_PLATFORM: PLATFORM_SENSOR},
            {FIELD_PATH: "/online", FIELD_NAME: "Online", FIELD_PLATFORM: PLATFORM_BINARY_SENSOR},
        ],
    })
    assert result["success"], result
    await hass.async_block_till_done()

    source = entry.subentries["test-source-subentry"]
    assert source.data[CONF_WEBHOOK_ID] == "test-http-data-bridge-webhook"
    assert {field[FIELD_PATH] for field in source.data[CONF_FIELDS]} == {"/temperature", "/online", "/new"}
    assert source.data[CONF_FIELD_SHAPES] == {"/new": ["object", "number"]}
    assert "PRIVATE_EXAMPLE" not in str(source.data) + str(result)
    assert registry.async_get(temperature.entity_id).id == temperature.id
    assert registry.async_get(online_id).id == online.id
    assert hass.states.get(temperature.entity_id).state == "19"
    assert hass.states.get(online.entity_id).state == "on"

    save["revision"] = (await _snapshot(ws))["revision"]
    result = await _ws_call(ws, {
        **save, "replace_mappings": False, "remove_paths": ["/online"],
        "fields": [{FIELD_PATH: "/temperature", FIELD_NAME: "Room temperature", FIELD_PLATFORM: PLATFORM_SENSOR, FIELD_UNIT: "K"}],
    })
    assert result["success"], result
    await hass.async_block_till_done()
    assert registry.async_get(online_id) is None
    assert registry.async_get(temperature.entity_id).id == temperature.id
    assert hass.states.get(temperature.entity_id).attributes["unit_of_measurement"] == "K"
    assert hass.states.get(temperature.entity_id).attributes["friendly_name"] == "Test source Room temperature"

    draft = (await _ws_call(ws, {
        "type": f"{DOMAIN}/source/prepare_sample", "sample_payload": '{"temperature":true}',
    }))["result"]
    save["revision"] = (await _snapshot(ws))["revision"]
    result = await _ws_call(ws, {
        **save, "replace_mappings": True, "draft_id": draft["draft_id"],
        "fields": [{FIELD_PATH: "/temperature", FIELD_NAME: "Warm", FIELD_PLATFORM: PLATFORM_BINARY_SENSOR}],
    })
    assert result["success"], result
    await hass.async_block_till_done()
    assert registry.async_get(temperature.entity_id) is None
    assert registry.async_get_entity_id("binary_sensor", DOMAIN, "test-source-id:/temperature")


async def test_saved_settings_are_reported_before_the_endpoint_is_ready(
    hass: HomeAssistant, hass_ws_client, entry_factory,
) -> None:
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    runtime = entry.runtime_data.sources["test-source-subentry"]
    revision = (await _snapshot(ws))["revision"]

    with patch.object(entry.runtime_data, "async_sync"):
        saved = await _ws_call(ws, {
            "type": f"{DOMAIN}/source/save", "source_id": "test-source-id", "revision": revision,
            "name": "Renamed source", "enabled": True, "local_only": True, "stale_after": 25,
            "replace_mappings": False,
        })
        assert saved["success"]
        response = await _ws_call(ws, {"type": f"{DOMAIN}/sources"})
        pending = response["result"]["sources"][0]
        assert pending["name"] == "Renamed source"
        assert not pending["endpoint_ready"]
        assert pending["status"] == "unloaded"
        assert runtime.webhook_registered and runtime.stale_after == 0

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    response = await _ws_call(ws, {"type": f"{DOMAIN}/sources"})
    assert (ready := response["result"]["sources"][0])["endpoint_ready"]
    assert ready["webhook_url"] == pending["webhook_url"]


async def test_prepare_pasted_sample_returns_mapping_metadata(
    hass: HomeAssistant,
    hass_ws_client,
    entry_factory,
) -> None:
    """Pasted JSON should become a transient draft with useful, bounded node metadata."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    message = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/prepare_sample",
            "sample_payload": '{"details":{"message":"hello"},"online":true}',
        },
    )
    assert message["success"] is True
    result = message["result"]
    assert result["draft_id"]
    nodes = {node["path"]: node for node in result["nodes"]}
    assert nodes[""]["kind"] == "object"
    assert nodes[""]["requires_attribute"] is True
    assert nodes["/details"]["kind"] == "object"
    assert nodes["/details/message"]["preview"] == "hello"
    assert nodes["/online"]["is_boolean"] is True

    cancel = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/draft/cancel",
            "draft_id": result["draft_id"],
        },
    )
    assert cancel["success"] is True


def test_numeric_text_metadata_uses_full_values():
    """Preview length and HA's raw state limit do not apply after conversion."""
    sample = {
        "negative": "-0." + "0" * 100 + "1",
        "positive": "3." + "1" * 300,
        "zero": "-1." + "9" * 100 + "e-700",
        "invalid": "3." + "1" * 300 + "text",
    }
    nodes = {node["path"]: node for node in management._sample_nodes(sample)}
    for path in ("/negative", "/positive", "/zero"):
        assert nodes[path]["truncated"]
        assert nodes[path]["validConversions"] == ["number"]
    assert nodes["/negative"]["negative_number"]
    assert nodes["/positive"]["requires_attribute"]
    assert "negative_number" not in nodes["/zero"]
    assert "validConversions" not in nodes["/invalid"]


async def test_prepare_null_root_sample_is_not_confused_with_missing_sample(
    hass: HomeAssistant,
    hass_ws_client,
    entry_factory,
) -> None:
    """JSON null is a valid root sample and must remain selectable."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    prepared = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/prepare_sample",
            "sample_payload": "null",
        },
    )
    assert prepared["success"] is True
    assert prepared["result"]["nodes"] == [
        {
            "path": "",
            "label": "$",
            "preview": "null",
            "suggested_name": "Value",
            "kind": "null",
            "is_boolean": False,
            "is_number": False,
            "requires_attribute": False,
        }
    ]

    cancelled = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/draft/cancel",
            "draft_id": prepared["result"]["draft_id"],
        },
    )
    assert cancelled["success"] is True


async def test_panel_can_add_source_from_pasted_sample(
    hass: HomeAssistant,
    hass_ws_client,
    entry_factory,
) -> None:
    """The panel should create a canonical ConfigSubentry with validated mappings."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    prepared = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/prepare_sample",
            "sample_payload": '{"temperature":21.4,"online":true,"details":{"a":1}}',
        },
    )
    draft_id = prepared["result"]["draft_id"]

    saved = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/save",
            "name": "Panel source",
            "enabled": True,
            "local_only": True,
            "stale_after": 90,
            "replace_mappings": True,
            "draft_id": draft_id,
            "fields": [
                {
                    FIELD_PATH: "/temperature",
                    FIELD_NAME: "Temperature",
                    FIELD_PLATFORM: PLATFORM_SENSOR,
                    "unit": "°C",
                },
                {
                    FIELD_PATH: "/online",
                    FIELD_NAME: "Online",
                    FIELD_PLATFORM: PLATFORM_BINARY_SENSOR,
                },
                {
                    FIELD_PATH: "/details",
                    FIELD_NAME: "Details",
                    FIELD_PLATFORM: PLATFORM_SENSOR,
                    FIELD_STORE_IN_ATTRIBUTE: True,
                },
            ],
        },
    )
    assert saved["success"] is True
    assert saved["result"]["created"] is True
    source_id = saved["result"]["source_id"]
    assert source_id
    assert "/api/webhook/" in saved["result"]["webhook_url"]

    await hass.async_block_till_done()
    source = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data.get(CONF_SOURCE_ID) == source_id
    )
    assert source.title == "Panel source"
    assert source.data[CONF_SOURCE_NAME] == "Panel source"
    assert source.data[CONF_STALE_AFTER] == 90
    assert source.data[CONF_LOCAL_ONLY] is True
    assert source.data[CONF_ENABLED] is True
    assert source.data[CONF_WEBHOOK_ID]
    assert source.data[CONF_FIELDS][2][FIELD_STORE_IN_ATTRIBUTE] is True


async def test_panel_rejects_mapping_incompatible_with_sample(
    hass: HomeAssistant,
    hass_ws_client,
    entry_factory,
) -> None:
    """Frontend callers cannot bypass the same entity-type/storage safety rules."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    prepared = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/prepare_sample",
            "sample_payload": '{"status":"running","details":{"a":1}}',
        },
    )
    draft_id = prepared["result"]["draft_id"]

    bad_binary = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/save",
            "name": "Invalid",
            "enabled": True,
            "local_only": True,
            "stale_after": 0,
            "replace_mappings": True,
            "draft_id": draft_id,
            "fields": [
                {
                    FIELD_PATH: "/status",
                    FIELD_NAME: "Status",
                    FIELD_PLATFORM: PLATFORM_BINARY_SENSOR,
                }
            ],
        },
    )
    assert bad_binary["success"] is False
    assert bad_binary["error"]["code"] == "invalid_mapping"

    bad_container = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/save",
            "name": "Invalid",
            "enabled": True,
            "local_only": True,
            "stale_after": 0,
            "replace_mappings": True,
            "draft_id": draft_id,
            "fields": [
                {
                    FIELD_PATH: "/details",
                    FIELD_NAME: "Details",
                    FIELD_PLATFORM: PLATFORM_SENSOR,
                }
            ],
        },
    )
    assert bad_container["success"] is False
    assert bad_container["error"]["code"] == "invalid_mapping"

    cancelled = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/draft/cancel",
            "draft_id": draft_id,
        },
    )
    assert cancelled["success"] is True


async def test_panel_edit_keep_mappings_preserves_source_and_webhook_identity(
    hass: HomeAssistant,
    hass_ws_client,
    entry_factory,
) -> None:
    """Simple frontend edits should not churn mappings, source ID, or webhook secret."""
    entry = entry_factory(local_only=True)
    source = entry.subentries["test-source-subentry"]
    old_fields = list(source.data[CONF_FIELDS])
    old_webhook_id = source.data[CONF_WEBHOOK_ID]
    old_source_id = source.data[CONF_SOURCE_ID]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    saved = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/save",
            "source_id": old_source_id,
            "revision": (await _snapshot(ws_client))["revision"],
            "name": "Renamed from panel",
            "enabled": False,
            "local_only": True,
            "stale_after": 300,
            "replace_mappings": False,
            "fields": [],
        },
    )
    assert saved["success"] is True
    assert saved["result"]["created"] is False
    await hass.async_block_till_done()

    updated = entry.subentries[source.subentry_id]
    assert updated.title == "Renamed from panel"
    assert updated.data[CONF_SOURCE_ID] == old_source_id
    assert updated.data[CONF_WEBHOOK_ID] == old_webhook_id
    assert updated.data[CONF_FIELDS] == old_fields
    assert updated.data[CONF_ENABLED] is False
    assert updated.data[CONF_STALE_AFTER] == 300


async def test_panel_live_capture_uses_temporary_endpoint_and_cancel_removes_it(
    hass: HomeAssistant,
    hass_client,
    hass_ws_client,
    entry_factory,
) -> None:
    """Live discovery from the panel should be temporary and explicitly cleanable."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    with patch(
        "custom_components.http_data_bridge.frontend_management.webhook.async_generate_id",
        return_value="panel-capture-webhook",
    ):
        started = await _ws_call(
            ws_client,
            {
                "type": f"{DOMAIN}/source/capture/start",
                "source_name": "Panel capture",
                "local_only": True,
            },
        )
    assert started["success"] is True
    draft_id = started["result"]["draft_id"]
    assert "panel-capture-webhook" in started["result"]["capture_url"]
    assert started["result"]["expires_at"]
    assert 0 < started["result"]["expires_in"] <= 900
    with patch.object(management, "monotonic", return_value=management.monotonic() + 120):
        waiting = await _ws_call(ws_client, {
            "type": f"{DOMAIN}/source/capture/status", "draft_id": draft_id,
        })
    assert not waiting["result"]["captured"]
    assert 0 < waiting["result"]["expires_in"] <= 780
    assert "panel-capture-webhook" in await _webhook_ids(ws_client)

    client: TestClient = await hass_client()
    response = await client.post(
        "/api/webhook/panel-capture-webhook",
        json={"message": "hello", "online": True},
    )
    assert response.status == HTTPStatus.OK

    duplicate = await client.post("/api/webhook/panel-capture-webhook", json={"other": 1})
    assert duplicate.status == 409
    assert await duplicate.json() == {"ok": False, "error": "already_captured"}
    status = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/capture/status",
            "draft_id": draft_id,
        },
    )
    assert status["success"] is True
    assert status["result"]["captured"] is True
    assert "/other" not in {node["path"] for node in status["result"]["nodes"]}
    renewed = await _ws_call(ws_client, {
        "type": f"{DOMAIN}/source/draft/renew", "draft_id": draft_id,
    })
    assert renewed["result"]["expires_at"] >= status["result"]["expires_at"]
    for result in (status["result"], renewed["result"]):
        assert waiting["result"]["expires_in"] < result["expires_in"] <= 900
    assert {node["path"] for node in status["result"]["nodes"]} >= {
        "",
        "/message",
        "/online",
    }

    cancelled = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/draft/cancel",
            "draft_id": draft_id,
        },
    )
    assert cancelled["success"] is True
    assert "panel-capture-webhook" not in await _webhook_ids(ws_client)

    # Home Assistant intentionally still returns HTTP 200 for unknown webhook IDs
    # so callers cannot probe whether a secret webhook exists. Registry state is
    # therefore the authoritative cleanup assertion above.
    response = await client.post(
        "/api/webhook/panel-capture-webhook",
        json={"message": "ignored after cancel"},
    )
    assert response.status == HTTPStatus.OK


async def test_panel_delete_removes_source_and_unregisters_webhook(
    hass: HomeAssistant,
    hass_client,
    hass_ws_client,
    entry_factory,
) -> None:
    """Deleting from the panel should use normal subentry cleanup and remove ingress."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)
    client: TestClient = await hass_client()

    assert "test-http-data-bridge-webhook" in await _webhook_ids(ws_client)
    before = await client.post(
        "/api/webhook/test-http-data-bridge-webhook",
        json={"temperature": 20, "online": True},
    )
    assert before.status == HTTPStatus.OK

    deleted = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/delete",
            "source_id": "test-source-id",
            "revision": (await _snapshot(ws_client))["revision"],
        },
    )
    assert deleted["success"] is True
    await hass.async_block_till_done()
    assert "test-source-subentry" not in entry.subentries
    assert "test-http-data-bridge-webhook" not in await _webhook_ids(ws_client)

    # Unknown webhook IDs deliberately receive a generic 200 from HA; the payload
    # is ignored and no HTTP Data Bridge runtime owns the endpoint anymore.
    after = await client.post(
        "/api/webhook/test-http-data-bridge-webhook",
        json={"temperature": 21, "online": True},
    )
    assert after.status == HTTPStatus.OK


async def test_concurrent_create_and_lost_response_are_idempotent(
    hass, entry_factory, hass_ws_client,
):
    """Retry during and after a blocked save, including a private example."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    left, right = await hass_ws_client(hass), await hass_ws_client(hass)
    draft = await _paste(left, '{"id":"private sample"}')
    request = _save_message(
        draft_id=draft, replace_mappings=True, use_sample_values=True,
        fields=[_mapping("/id", "ID")],
    )
    started, resume = asyncio.Event(), asyncio.Event()
    real_prepare = management._prepare_endpoint

    async def stalled(*args):
        started.set()
        await resume.wait()
        return await real_prepare(*args)

    with patch.object(management, "_prepare_endpoint", side_effect=stalled) as prepare:
        first = asyncio.create_task(_ws_call(left, request))
        try:
            await asyncio.wait_for(started.wait(), 5)
            second = asyncio.create_task(_ws_call(right, request))
            await asyncio.sleep(0)
        finally:
            resume.set()
        saved, retried = await asyncio.gather(first, second)
        later = await _ws_call(left, request)
    assert saved["success"] and retried["success"] and later["success"]
    assert prepare.await_count == 1
    assert len(entry.subentries) == 2
    assert saved["result"]["source_id"] == retried["result"]["source_id"] == later["result"]["source_id"]
    assert "private sample" in saved["result"]["sample_json"]
    assert "private sample" not in str(management._receipts(hass))
    assert "sample_json" not in retried["result"] and retried["result"]["sample_warning"]
    assert draft not in management._drafts(hass)
    changed = await _ws_call(right, {**request, "name": "Another"})
    assert changed["error"]["code"] == "source_changed" and len(entry.subentries) == 2


@pytest.mark.parametrize("capture", [False, True])
async def test_endpoint_created_after_draft_cancellation_is_cleaned(
    hass, entry_factory, hass_ws_client, capture,
):
    """Cancellation during provider I/O revokes the reservation and late URL."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    started, resume = asyncio.Event(), asyncio.Event()
    cloud = Mock()
    cloud.async_delete_cloudhook = AsyncMock()

    async def delayed_create(*args):
        started.set()
        await resume.wait()
        return "https://hooks.example/temporary"

    cloud.async_get_or_create_cloudhook = AsyncMock(side_effect=delayed_create)
    hass.config.components.add("cloud")
    with patch.object(webhooks, "_get_cloud_component", return_value=cloud):
        request = (
            {"type": f"{DOMAIN}/source/capture/start", "local_only": False} if capture
            else _save_message(
                draft_id=await _paste(ws, '{"x":1}'), local_only=False,
                replace_mappings=True, fields=[_mapping("/x", "X")],
            )
        )
        saving = asyncio.create_task(_ws_call(ws, request))
        try:
            await asyncio.wait_for(started.wait(), 5)
            await management.async_cleanup_management_drafts(hass)
        finally:
            resume.set()
        result = await saving
        assert not result["success"]
        cloud.async_delete_cloudhook.assert_awaited_once()
        assert len(entry.subentries) == 1
        assert not management._drafts(hass)


async def test_capture_cleanup_failure_does_not_mask_save(
    hass, entry_factory, hass_ws_client, hass_client,
):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    cloud = Mock()
    cloud.CloudNotAvailable = ConnectionError
    cloud.async_get_or_create_cloudhook = AsyncMock(return_value="https://hooks.example/temp")
    cloud.async_delete_cloudhook = AsyncMock(side_effect=TimeoutError())
    hass.config.components.add("cloud")
    with patch.object(webhooks, "_get_cloud_component", return_value=cloud):
        started = await _ws_call(ws, {
            "type": f"{DOMAIN}/source/capture/start", "local_only": False,
        })
        draft = management._drafts(hass)[started["result"]["draft_id"]]
        client = await hass_client()
        path = "/api/webhook/" + draft.capture_webhook_id
        assert (await client.post(path, json={"temp": 12})).status == 200
        saved = await _ws_call(ws, _save_message(
            draft_id=draft.draft_id, replace_mappings=True, fields=[_mapping("/temp", "Temp")],
        ))
        await hass.async_block_till_done()
        assert saved["success"] and len(entry.subentries) == 2
        assert draft.draft_id not in management._drafts(hass)
        assert not draft.capture_registered
        assert pending_cleanup(hass).counts["cloudhooks"] == 1
        cloud.async_delete_cloudhook.side_effect = None
        await pending_cleanup(hass).async_run()
        assert pending_cleanup(hass).counts["cloudhooks"] == 0


@pytest.mark.parametrize(
    ("preset", "unit", "device_class", "state_class"),
    [
        ("temperature", "°C", "temperature", "measurement"),
        ("temperature", "°F", "temperature", "measurement"),
        ("power", "W", "power", "measurement"),
        ("power", "kW", "power", "measurement"),
        ("energy_increasing", "kWh", "energy", "total_increasing"),
        ("", "W", None, None),
    ],
)
async def test_measurement_presets_publish_ha_metadata(
    hass, entry_factory, hass_ws_client, hass_client, preset, unit, device_class, state_class
):
    """Only explicit presets add statistics metadata. Reload preserves it."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    draft = await _paste(ws, '{"reading":18.5}')
    request = _save_message(
        replace_mappings=True, draft_id=draft,
        fields=[_mapping("/reading", "Reading", unit=unit, preset=preset)],
    )
    saved = await _ws_call(ws, request)
    assert saved["success"], saved
    await hass.async_block_till_done()
    source = await _snapshot(ws, saved["result"]["source_id"])
    field = source["fields"][0]
    assert field["preset"] == preset and field["unit"] == unit
    client = await hass_client()
    path = urlsplit(source["webhook_url"]).path
    assert (await client.post(path, json={"reading": 18.5})).status == 200
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(field["entity_id"])
    assert state.state not in ("unknown", "unavailable")
    assert state.attributes.get("device_class") == device_class
    assert state.attributes.get("state_class") == state_class
    if preset == "energy_increasing":
        await client.post(path, json={"reading": -1})
        assert hass.states.get(field["entity_id"]).state == "unavailable"
        await client.post(path, json={"reading": 0})
        assert float(hass.states.get(field["entity_id"]).state) == 0


async def test_measurement_presets_reject_unsupported_combinations(
    hass, entry_factory, hass_ws_client
):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    draft = await _paste(ws, '{"x":-1,"y":true}')
    for field in [
        _mapping("/x", "X", unit="W", preset="temperature"),
        _mapping("/x", "X", unit="kWh", preset="energy_increasing"),
        _mapping("/x", "X", unit="kW", preset="unsupported"),
        _mapping("/x", "X", preset="power", store_in_attribute=True),
        _mapping("/y", "Y", PLATFORM_BINARY_SENSOR, preset="power"),
    ]:
        result = await _ws_call(ws, _save_message(
            replace_mappings=True, draft_id=draft, fields=[field],
        ))
        assert result["error"]["code"] == "invalid_mapping"
    assert len(entry.subentries) == 1
    await _ws_call(ws, {"type": f"{DOMAIN}/source/draft/cancel", "draft_id": draft})


async def test_contextual_names_and_on_demand_draft_text(hass, entry_factory, hass_ws_client):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    message = "café" * 70
    prepared = await _ws_call(ws, {
        "type": f"{DOMAIN}/source/prepare_sample",
        "sample_payload": json.dumps({
            "a.b": 1, "a": {"b": 2}, "notes": message,
            "rooms": [{"temperature": 16}, {"temperature": 17}],
        }),
    })
    draft = prepared["result"]
    by_path = {node["path"]: node for node in draft["nodes"]}
    assert by_path["/a.b"]["label"] != by_path["/a/b"]["label"]
    assert by_path["/rooms/0/temperature"]["suggested_name"] == "Item 1 Temperature"
    assert by_path["/rooms/1/temperature"]["suggested_name"] == "Item 2 Temperature"
    assert by_path["/notes"]["truncated"] and len(by_path["/notes"]["preview"]) == 80
    assert message not in str(draft)
    request = {
        "type": f"{DOMAIN}/source/draft/value", "draft_id": draft["draft_id"], "path": "/notes",
    }
    assert (await _ws_call(ws, request))["result"]["value"] == message
    await _ws_call(ws, {"type": f"{DOMAIN}/source/draft/cancel", "draft_id": draft["draft_id"]})
    assert (await _ws_call(ws, request))["error"]["code"] == "not_found"


async def test_failed_reply_cannot_reopen_committed_draft(hass, entry_factory, hass_ws_client):
    """Simulate a connection failure inside send_result, then use a new socket."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    draft = await _paste(ws, '{"x": 1}')
    message = _save_message(
        draft_id=draft, replace_mappings=True, fields=[_mapping("/x", "X")],
        remove_paths=[], use_sample_values=False,
    )
    disconnected = Mock()
    disconnected.send_result.side_effect = ConnectionResetError
    with pytest.raises(ConnectionResetError):
        await management._async_save(hass, disconnected, {**message, "id": 99})
    assert draft not in management._drafts(hass)
    saved_id = management._receipts(hass)[draft].source_id
    new_client = await hass_ws_client(hass)
    retried = await _ws_call(new_client, message)
    assert retried["success"] and retried["result"]["source_id"] == saved_id
    assert len(entry.subentries) == 2


async def test_failed_endpoint_before_commit_allows_retry(hass, entry_factory, hass_ws_client):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    draft = await _paste(ws, '{"value": 7}')
    request = _save_message(
        draft_id=draft, replace_mappings=True, fields=[_mapping("/value", "Value")],
    )
    with patch.object(management, "_prepare_endpoint", side_effect=TimeoutError()):
        error = await _ws_call(ws, request)
    assert error["error"]["code"] == "save_failed"
    assert draft in management._drafts(hass)
    assert draft not in management._receipts(hass)
    assert len(entry.subentries) == 1
    assert (await _ws_call(ws, request))["success"]
    assert len(entry.subentries) == 2


async def test_out_of_range_timeout_cannot_break_saved_entry(hass, entry_factory, hass_ws_client):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    source = await _snapshot(ws)
    for value in ("123456789012345678901", "-1", str(2**53), "0.5"):
        response = await _ws_call(ws, _save_message(source, stale_after=value))
        assert response["error"]["code"] == "invalid_input"
        assert (await _snapshot(ws))["revision"] == source["revision"]


async def test_mixed_legacy_array_example_matches_every_mapping(
    hass, hass_ws_client, hass_client, entry_factory,
):
    """Rediscover a second list item while the first is absent from the sample."""
    entry = entry_factory(local_only=True, fields=[_mapping("/0/online", "Online", PLATFORM_BINARY_SENSOR)])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    before = await _snapshot(ws)
    saved = await _ws_call(ws, _save_message(
        before, replace_mappings=True, draft_id=await _paste(ws, '[{},{"temp":23}]'),
        fields=[_mapping("/1/temp", "Temperature", unit="°C")],
    ))
    assert saved["success"], saved
    await hass.async_block_till_done()
    example = (await _snapshot(ws))["example"]
    client = await hass_client()
    response = await client.post(urlsplit(before["webhook_url"]).path, json=example["body"])
    assert (await response.json())["matched"] == 2
    assert example["body"] == [{"online": True}, {"temp": 21.5}]


@pytest.mark.parametrize(
    ("stage", "error"),
    [("registration", ValueError), ("cancel", asyncio.CancelledError), ("reply", ConnectionResetError)],
)
async def test_interrupted_capture_start_releases_draft(
    hass, entry_factory, hass_ws_client, stage, error,
):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    before = await _webhook_ids(ws)
    connection = Mock()
    connection.send_result.side_effect = ConnectionResetError()
    resolve = AsyncMock(return_value=("https://hooks.example/capture", "https://hooks.example/capture", True))
    if stage == "cancel":
        resolve.side_effect = asyncio.CancelledError()
    webhook_id = "new-capture"
    if stage == "registration":
        webhook_id = entry.subentries["test-source-subentry"].data[CONF_WEBHOOK_ID]
    with (
        patch.object(management.webhook, "async_generate_id", return_value=webhook_id),
        patch.object(management, "async_resolve_webhook_url", resolve),
        patch.object(management, "async_cleanup_cloudhook") as cleanup,
    ):
        try:
            with pytest.raises(error):
                await unwrap(management.websocket_capture_start)(
                    hass, connection, {"id": 9, "local_only": False}
                )
            assert not management._drafts(hass)
            assert await _webhook_ids(ws) == before
            if stage == "reply":
                cleanup.assert_awaited_once_with(hass, webhook_id)
        finally:
            await management.async_cleanup_management_drafts(hass)


async def test_panel_disabled_creation_waits_for_enable(hass, entry_factory, hass_ws_client):
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ws = await hass_ws_client(hass)
    cloud = Mock()
    cloud.async_get_or_create_cloudhook = AsyncMock(return_value="https://hooks.example/enabled")
    hass.config.components.add("cloud")
    with patch.object(webhooks, "_get_cloud_component", return_value=cloud):
        saved = await _ws_call(ws, _save_message(
            draft_id=await _paste(ws, '{"x":1}'), replace_mappings=True,
            fields=[_mapping("/x", "X")], enabled=False, local_only=False,
        ))
        assert saved["success"], saved
        await hass.async_block_till_done()
        cloud.async_get_or_create_cloudhook.assert_not_awaited()
        source = await _snapshot(ws, saved["result"]["source_id"])
        assert (await _ws_call(ws, _save_message(source, enabled=True)))["success"]
        await hass.async_block_till_done()
        cloud.async_get_or_create_cloudhook.assert_awaited_once()


async def test_failed_sample_reply_discards_private_draft(hass):
    connection = Mock()
    connection.send_result.side_effect = ConnectionResetError()
    try:
        with pytest.raises(ConnectionResetError):
            await unwrap(management.websocket_prepare_sample)(
                hass, connection, {"id": 8, "sample_payload": '{"private":"sample"}'}
            )
        assert not management._drafts(hass)
    finally:
        await management.async_cleanup_management_drafts(hass)


async def test_unencodable_paste_returns_validation_error(hass):
    connection = Mock()
    await unwrap(management.websocket_prepare_sample)(
        hass, connection, {"id": 7, "sample_payload": '"\ud83d"'}
    )
    connection.send_error.assert_called_once_with(7, "invalid_json", "Enter valid JSON")
    assert not management._drafts(hass)
