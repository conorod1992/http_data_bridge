"""Full frontend source-management contract tests for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import json
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp.test_utils import TestClient
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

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
    assert response.status == 200 and await response.json() == {"ok": True}
    observed = (await current())["last_request"]
    assert observed["applied"] == 1 and observed["unmatched"] == {"1": "missing"}
    response = await client.post(url, json={"vehicle": {"status": "ready"}})
    assert response.status == 200 and await response.json() == {"ok": True}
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
    assert "panel-capture-webhook" in await _webhook_ids(ws_client)

    client: TestClient = await hass_client()
    response = await client.post(
        "/api/webhook/panel-capture-webhook",
        json={"message": "hello", "online": True},
    )
    assert response.status == HTTPStatus.OK

    status = await _ws_call(
        ws_client,
        {
            "type": f"{DOMAIN}/source/capture/status",
            "draft_id": draft_id,
        },
    )
    assert status["success"] is True
    assert status["result"]["captured"] is True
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
